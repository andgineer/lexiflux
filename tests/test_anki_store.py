import asyncio
import hashlib
import logging
import threading
from dataclasses import replace
from pathlib import Path

import allure
import pytest
from anki.collection import Collection
from anki.errors import SyncError, SyncErrorKind
from anki.sync import SyncAuth
from anki.sync_pb2 import SyncCollectionResponse

from lexiflux.anki import registry
from lexiflux.anki.notes import (
    FIELD_NAMES,
    NOTE_TYPE_NAME,
    TEMPLATE_NAMES,
    MisconfiguredNoteTypeError,
    WordKey,
    media_name,
)
from lexiflux.anki.store import SYNC_INTERVAL_SECONDS, account_id
from lexiflux.anki.sync import (
    FullSyncRequiredError,
    LoginRejectedError,
    LoginRequiredError,
    PylibSyncBackend,
)
from tests.anki_fakes import (
    FakeClock,
    FakeSyncBackend,
    MemoryPersistence,
    make_store,
    pending_row,
)

pytestmark = [allure.epic("Instant Anki"), allure.feature("Anki store")]

NO_CHANGES = SyncCollectionResponse.NO_CHANGES
FULL_SYNC = SyncCollectionResponse.FULL_SYNC
FULL_UPLOAD = SyncCollectionResponse.FULL_UPLOAD
FULL_DOWNLOAD = SyncCollectionResponse.FULL_DOWNLOAD


@pytest.fixture
def folder(tmp_path) -> Path:
    return tmp_path / "account"


async def add(store, persistence, term: str, **values) -> WordKey:
    row = pending_row(term, **values)
    persistence.save_row(row)
    await store.write_word(row.key)
    return row.key


def fronts(store) -> list[str]:
    collection = store.collection
    return sorted(collection.get_note(nid)["Front"] for nid in collection.find_notes(""))


async def opened(folder, persistence=None, backend=None, clock=None):
    persistence = persistence or MemoryPersistence()
    backend = backend or FakeSyncBackend([NO_CHANGES])
    store = make_store(folder, persistence, backend, clock)
    await store.open()
    return store, persistence, backend


# Ported from echo-words: tests/test_anki.py


async def test_fresh_collection_bootstraps_by_download_and_follows_the_shard(folder):
    persistence = MemoryPersistence()
    backend = FakeSyncBackend([FULL_SYNC])
    store = make_store(folder, persistence, backend)
    await store.open()
    try:
        assert backend.login_calls == [("owner@example.com", "secret", None)]
        assert backend.full_downloads == [("https://shard/", 42)]
        assert persistence.auth == SyncAuth(hkey="persisted-key", endpoint="https://shard/")
    finally:
        await store.close()


async def test_failed_bootstrap_is_retried_after_restart_despite_collection_file(folder):
    persistence = MemoryPersistence()
    first_backend = FakeSyncBackend(
        [FULL_SYNC],
        full_download_error=RuntimeError("temporary download failure"),
    )
    first = make_store(folder, persistence, first_backend)

    with pytest.raises(RuntimeError, match="temporary download failure"):
        await first.open()

    assert first.collection is None
    assert first.collection_path.exists()
    assert first.bootstrap_path.exists()

    second_backend = FakeSyncBackend([FULL_SYNC])
    second = make_store(folder, persistence, second_backend)
    await second.open()
    try:
        assert second_backend.full_downloads == [("https://shard/", 42)]
        assert not second.bootstrap_path.exists()
    finally:
        await second.close()

    established_backend = FakeSyncBackend([])
    established = make_store(folder, persistence, established_backend)
    await established.open()
    try:
        # The sync scheduled at the end of open() has not run yet: no bootstrap, no login.
        assert established_backend.auths == []
        assert established_backend.login_calls == []
        assert established_backend.full_downloads == []
        await established.wait_for_sync()
        assert [auth.hkey for auth in established_backend.auths] == ["persisted-key"]
        assert established_backend.login_calls == []
    finally:
        await established.close()


async def test_sync_is_debounced_and_reuses_the_persisted_hkey(folder):
    clock = FakeClock()
    persistence = MemoryPersistence()
    first_backend = FakeSyncBackend([NO_CHANGES] * 3)
    first = make_store(folder, persistence, first_backend, clock)
    await first.open()
    try:
        await add(first, persistence, "one")
        await add(first, persistence, "two")
        await first.wait_for_sync()
        # The bootstrap, the post-open sync carrying "one", then one more carrying "two".
        assert len(first_backend.auths) == 3
        assert clock.delays == [SYNC_INTERVAL_SECONDS, SYNC_INTERVAL_SECONDS]
    finally:
        await first.close()

    second_clock = FakeClock()
    second_backend = FakeSyncBackend([NO_CHANGES])
    second = make_store(folder, persistence, second_backend, second_clock)
    await second.open()
    try:
        await add(second, persistence, "three")
        await second.wait_for_sync()
        assert second_backend.login_calls == []
        assert [auth.hkey for auth in second_backend.auths] == ["persisted-key"]
        assert [auth.endpoint for auth in second_backend.auths] == ["https://shard/"]
        assert second_clock.delays == []
    finally:
        await second.close()


async def test_changed_account_invalidates_persisted_auth(folder):
    persistence = MemoryPersistence()
    first = make_store(folder, persistence, FakeSyncBackend([NO_CHANGES]))
    await first.open()
    await first.close()

    persistence.username = "other@example.com"
    second_backend = FakeSyncBackend([NO_CHANGES])
    second = make_store(folder, persistence, second_backend)
    await second.open()
    try:
        await add(second, persistence, "receive")
        await second.wait_for_sync()
        assert second_backend.login_calls == [("other@example.com", "secret", None)]
    finally:
        await second.close()


async def test_auth_error_discards_persisted_key_and_relogs_in(folder):
    auth_error = SyncError("expired", None, None, None, SyncErrorKind.AUTH)
    backend = FakeSyncBackend([auth_error, NO_CHANGES])
    store = make_store(folder, MemoryPersistence(), backend)

    await store.open()
    try:
        assert backend.login_calls == [
            ("owner@example.com", "secret", None),
            ("owner@example.com", "secret", None),
        ]
        assert len(backend.auths) == 2
    finally:
        await store.close()


async def test_transient_sync_failure_retries_on_the_next_debounce_tick(folder, caplog):
    clock = FakeClock()
    backend = FakeSyncBackend([NO_CHANGES, RuntimeError("temporary outage"), NO_CHANGES])
    persistence = MemoryPersistence()
    store = make_store(folder, persistence, backend, clock)
    await store.open()
    try:
        with caplog.at_level(logging.WARNING, logger="lexiflux.anki.store"):
            await add(store, persistence, "receive")
            await store.wait_for_sync()
        assert len(backend.auths) == 3
        assert clock.delays == [SYNC_INTERVAL_SECONDS, SYNC_INTERVAL_SECONDS]
        assert "temporary outage" in caplog.text
        assert store.sync_error is None
    finally:
        await store.close()


async def test_sync_status_reads_collection_state_after_a_restart(folder):
    persistence = MemoryPersistence()
    store, _, _ = await opened(folder, persistence)
    store.collection.db.execute("update col set ls = ?", store.collection.mod)
    key = await add(store, persistence, "Hand")
    persistence.word_rows[key] = replace(
        persistence.word_rows[key],
        reached_ankiweb=True,
        changed_since=False,
    )
    await store.close()
    store = make_store(folder, persistence, FakeSyncBackend([]))
    await store.open()
    try:
        store._sync_generation = 0
        store._synced_generation = 0
        assert (await store.status()).unsynced_changes is True
    finally:
        await store.close()


class BlockingRetryClock(FakeClock):
    def __init__(self) -> None:
        super().__init__()
        self.second_sleep = asyncio.Event()

    async def sleep(self, delay: float) -> None:
        await super().sleep(delay)
        if len(self.delays) > 1:
            await self.second_sleep.wait()


async def until_sync_error(store) -> str:
    while store.sync_error is None:
        await asyncio.sleep(0)
    return store.sync_error


async def test_a_required_full_sync_is_surfaced_and_never_auto_resolved(folder, caplog):
    clock = BlockingRetryClock()
    backend = FakeSyncBackend([NO_CHANGES, FULL_SYNC])
    persistence = MemoryPersistence()
    store = make_store(folder, persistence, backend, clock)
    await store.open()
    try:
        with caplog.at_level(logging.ERROR, logger="lexiflux.anki.store"):
            await add(store, persistence, "receive")
            while store.sync_error is None:
                await asyncio.sleep(0)
        assert "one-way full sync" in store.sync_error
        assert "requires manual resolution" in caplog.text
        assert backend.full_downloads == []
        assert (await store.status()).full_sync_required is True
    finally:
        await store.close()


@pytest.mark.parametrize("wrong_part", ["fields", "templates"])
async def test_a_preexisting_incompatible_note_type_fails_without_adding(
    folder,
    wrong_part,
    caplog,
):
    store, persistence, _ = await opened(folder)
    try:
        models = store.collection.models
        model = models.new(NOTE_TYPE_NAME)
        fields = FIELD_NAMES if wrong_part == "templates" else ("Front", "Wrong")
        for name in fields:
            models.add_field(model, models.new_field(name))
        templates = TEMPLATE_NAMES if wrong_part == "fields" else ("Card 1", "Wrong")
        for index, name in enumerate(templates):
            template = models.new_template(name)
            template["qfmt"] = "{{Front}}" if index == 0 else f"{name} {{{{{fields[1]}}}}}"
            models.add_template(model, template)
        models.add(model)

        with (
            caplog.at_level(logging.WARNING, logger="lexiflux.anki.notes"),
            pytest.raises(MisconfiguredNoteTypeError, match="fix or delete it in Anki"),
        ):
            await add(store, persistence, "receive")
        assert store.collection.note_count() == 0
        assert "Wrong" in caplog.text and "expected" in caplog.text
    finally:
        await store.close()


async def test_collection_errors_propagate_to_the_caller(folder, monkeypatch):
    store, persistence, _ = await opened(folder)
    try:

        def fail(_note, _deck_id):
            raise RuntimeError("collection broke")

        monkeypatch.setattr(store.collection, "add_note", fail)
        with pytest.raises(RuntimeError, match="collection broke"):
            await add(store, persistence, "receive")
    finally:
        await store.close()


async def test_media_name_uses_slug_hash_and_the_name_returned_by_anki(folder):
    store, persistence, _ = await opened(folder)
    try:
        term = "go over"
        digest = hashlib.sha1(term.encode(), usedforsecurity=False).hexdigest()[:8]
        requested = f"lexiflux-en-go-over-{digest}.wav"
        media_dir = Path(store.collection.media.dir())
        (media_dir / requested).write_bytes(b"old file")
        key = await add(store, persistence, term)

        filename = await store.add_recording(key, b"new audio")

        assert filename != requested
        assert filename.startswith(f"lexiflux-en-go-over-{digest}")
        first = store.collection.get_note(persistence.row(key).note_ids[0])
        assert first["Front"] == f"go over [sound:{filename}]"
        assert (media_dir / filename).read_bytes() == b"new audio"
        assert (media_dir / requested).read_bytes() == b"old file"
    finally:
        await store.close()


async def test_equal_slugs_get_distinct_hashes_in_their_media_names(folder):
    store, persistence, _ = await opened(folder)
    try:
        spaced = await store.add_recording(await add(store, persistence, "go over"), b"audio")
        hyphenated = await store.add_recording(await add(store, persistence, "go-over"), b"audio")
        assert spaced != hyphenated
        assert spaced.startswith("lexiflux-en-go-over-")
        assert hyphenated.startswith("lexiflux-en-go-over-")
    finally:
        await store.close()


async def test_cancelled_write_finishes_its_writer_before_collection_close(folder, monkeypatch):
    store, persistence, _ = await opened(folder)
    original = store._write_word_blocking
    writer_started = threading.Event()
    release_writer = threading.Event()
    writer_finished = threading.Event()

    def blocked_write(*args):
        writer_started.set()
        release_writer.wait()
        try:
            return original(*args)
        finally:
            writer_finished.set()

    monkeypatch.setattr(store, "_write_word_blocking", blocked_write)
    row = pending_row("receive")
    persistence.save_row(row)
    write_task = asyncio.create_task(store.write_word(row.key))
    while not writer_started.is_set():
        await asyncio.sleep(0)

    write_task.cancel()
    close_task = asyncio.create_task(store.close())
    await asyncio.sleep(0)
    assert not write_task.done()
    assert not close_task.done()
    assert store.collection is not None

    release_writer.set()
    with pytest.raises(asyncio.CancelledError):
        await write_task
    await close_task

    assert writer_finished.is_set()
    assert store.collection is None


@pytest.mark.parametrize("raises", [False, True])
async def test_full_download_closes_and_reopens_collection_even_on_failure(raises):
    calls = []

    class FullSyncCollection:
        path = "account/collection.anki2"

        def close_for_full_sync(self):
            calls.append("close")

        def full_upload_or_download(self, **kwargs):
            calls.append(("download", kwargs))
            if raises:
                raise RuntimeError("download failed")

        def reopen(self, *, after_full_sync):
            calls.append(("reopen", after_full_sync))

    collection = FullSyncCollection()
    auth = SyncAuth(hkey="key", endpoint="http://127.0.0.1/")
    backend = PylibSyncBackend()

    if raises:
        with pytest.raises(RuntimeError, match="download failed"):
            backend.full_download(collection, auth, 42)
    else:
        backend.full_download(collection, auth, 42)

    assert calls == [
        "close",
        ("download", {"auth": auth, "server_usn": 42, "upload": False}),
        ("reopen", True),
    ]


# lexiflux's own


async def test_a_word_becomes_three_notes_of_the_lexiflux_note_type(folder):
    store, persistence, _ = await opened(folder)
    try:
        key = await add(store, persistence, "Haus")
        row = persistence.row(key)
        assert len(row.note_ids) == 3
        notes = [store.collection.get_note(note_id) for note_id in row.note_ids]
        assert [(note["Front"], note["Back"]) for note in notes] == list(row.fields)
        model = store.collection.models.by_name(NOTE_TYPE_NAME)
        assert tuple(field["name"] for field in model["flds"]) == FIELD_NAMES
        assert row.changed_since and not row.reached_ankiweb
    finally:
        await store.close()


async def test_after_an_empty_account_bootstrap_the_upload_answer_uploads(folder):
    persistence = MemoryPersistence()
    backend = FakeSyncBackend([NO_CHANGES, FULL_UPLOAD], status_required=FULL_UPLOAD)
    store = make_store(folder, persistence, backend)
    await store.open()
    try:
        assert persistence.empty is True
        state = await store.status()
        assert state.full_sync_required is False
        key = await add(store, persistence, "Haus")
        await store.wait_for_sync()
        assert backend.full_uploads == [("https://shard/", 42)]
        assert persistence.empty is False
        assert persistence.row(key).reached_ankiweb is True
        backend.status_required = NO_CHANGES
        assert (await store.status()).full_sync_required is False
    finally:
        await store.close()


async def test_an_upload_answer_outside_an_empty_account_bootstrap_uploads_nothing(folder):
    persistence = MemoryPersistence()
    backend = FakeSyncBackend([FULL_SYNC, FULL_UPLOAD], status_required=FULL_UPLOAD)
    store = make_store(folder, persistence, backend, BlockingRetryClock())
    await store.open()
    try:
        assert persistence.empty is False
        await add(store, persistence, "Haus")
        assert "one-way full sync" in await until_sync_error(store)
        assert backend.full_uploads == []
        assert (await store.status()).full_sync_required is True
    finally:
        await store.close()


async def test_another_devices_upload_after_an_empty_bootstrap_is_downloaded(folder):
    persistence = MemoryPersistence()
    backend = FakeSyncBackend([NO_CHANGES, FULL_DOWNLOAD])
    store = make_store(folder, persistence, backend)
    await store.open()
    try:
        await store.wait_for_sync()
        assert backend.full_downloads == [("https://shard/", 42)]
        assert persistence.empty is False
        assert store.sync_error is None
    finally:
        await store.close()


async def test_a_download_bootstrap_clears_an_earlier_empty_account_flag(tmp_path):
    persistence = MemoryPersistence()
    first = make_store(tmp_path / "a", persistence, FakeSyncBackend([NO_CHANGES]))
    await first.open()
    await first.close()
    assert persistence.empty is True

    backend = FakeSyncBackend([FULL_SYNC, FULL_UPLOAD])
    second = make_store(tmp_path / "b", persistence, backend, BlockingRetryClock())
    await second.open()
    try:
        assert persistence.empty is False
        await add(second, persistence, "Haus")
        assert "one-way full sync" in await until_sync_error(second)
        assert backend.full_uploads == []
    finally:
        await second.close()


async def test_a_translation_update_keeps_the_note_and_its_review_state(folder):
    store, persistence, _ = await opened(folder)
    try:
        key = await add(store, persistence, "Haus")
        row = persistence.row(key)
        card = store.collection.get_note(row.note_ids[0]).cards()[0]
        card.due = 1234
        store.collection.update_card(card)

        persistence.save_row(replace(row, fields=pending_row("Haus", translation="house").fields))
        await store.write_word(key)

        assert persistence.row(key).note_ids == row.note_ids
        note = store.collection.get_note(row.note_ids[0])
        assert note["Back"].startswith("house<br><br>")
        assert note.cards()[0].due == 1234
    finally:
        await store.close()


async def test_a_deleted_recorded_note_is_not_re_added(folder):
    store, persistence, _ = await opened(folder)
    try:
        key = await add(store, persistence, "Haus")
        first = persistence.row(key).note_ids[0]
        store.collection.remove_notes([first])

        await store.write_word(key)

        assert store.collection.note_count() == 2
        assert persistence.row(key).note_ids[0] == first
    finally:
        await store.close()


async def test_a_crash_between_adding_and_recording_ids_adds_nothing_twice(folder):
    store, persistence, _ = await opened(folder)
    try:
        key = await add(store, persistence, "Haus")
        recorded = persistence.row(key).note_ids
        # As if the process died before the ids reached the database.
        persistence.save_row(replace(persistence.row(key), note_ids=None))

        await store.write_word(key)

        assert store.collection.note_count() == 3
        assert persistence.row(key).note_ids == recorded
    finally:
        await store.close()


async def test_the_crash_recovery_search_finds_notes_that_carry_a_recording(folder):
    store, persistence, _ = await opened(folder)
    try:
        key = await add(store, persistence, "Haus")
        filename = await store.add_recording(key, b"audio")
        recorded = persistence.row(key).note_ids
        persistence.save_row(replace(persistence.row(key), note_ids=None, recording=""))

        await store.write_word(key)

        assert store.collection.note_count() == 3
        row = persistence.row(key)
        assert row.note_ids == recorded
        assert row.recording == filename
    finally:
        await store.close()


async def test_a_recording_before_the_notes_is_written_with_them(folder):
    store, persistence, _ = await opened(folder)
    try:
        row = pending_row("Haus")
        persistence.save_row(row)

        filename = await store.add_recording(row.key, b"audio")

        assert filename
        assert persistence.row(row.key).note_ids is None
        assert persistence.row(row.key).recording == filename
        assert store.collection.note_count() == 0

        await store.write_word(row.key)

        first = store.collection.get_note(persistence.row(row.key).note_ids[0])
        assert first["Front"].endswith(f"[sound:{filename}]")
    finally:
        await store.close()


@pytest.mark.parametrize(
    "term",
    ['say "hi"', "a\\b", "re:a.b", "nc:x", "x_y", "a*b", "a(b)c", "-neg", "Über", "a:b"],
)
async def test_the_recovery_search_finds_awkward_terms_exactly(folder, term):
    store, persistence, _ = await opened(folder)
    try:
        key = await add(store, persistence, term)
        recorded = persistence.row(key).note_ids
        persistence.save_row(replace(persistence.row(key), note_ids=None))

        await store.write_word(key)

        assert store.collection.note_count() == 3
        assert persistence.row(key).note_ids == recorded
    finally:
        await store.close()


async def test_a_word_recorded_while_the_note_type_is_misconfigured_is_written_later(folder):
    store, persistence, _ = await opened(folder)
    try:
        models = store.collection.models
        model = models.new(NOTE_TYPE_NAME)
        for name in ("Front", "Wrong"):
            models.add_field(model, models.new_field(name))
        template = models.new_template("Card 1")
        template["qfmt"] = "{{Front}}"
        models.add_template(model, template)
        models.add(model)
        with pytest.raises(MisconfiguredNoteTypeError):
            await add(store, persistence, "Haus")
        models.remove(models.by_name(NOTE_TYPE_NAME)["id"])

        await store.write_pending()

        assert len(persistence.row(WordKey("en", "Haus")).note_ids) == 3
    finally:
        await store.close()


async def test_a_word_recorded_while_the_bootstrap_fails_is_written_after_the_next_open(folder):
    persistence = MemoryPersistence()
    persistence.save_row(pending_row("Haus"))
    failing = make_store(folder, persistence, FakeSyncBackend([RuntimeError("offline")]))
    with pytest.raises(RuntimeError, match="offline"):
        await failing.open()

    store = make_store(folder, persistence, FakeSyncBackend([NO_CHANGES]))
    await store.open()
    try:
        assert len(persistence.row(WordKey("en", "Haus")).note_ids) == 3
    finally:
        await store.close()


async def test_the_sync_marks_rows_and_the_bootstrap_marks_nothing(folder):
    persistence = MemoryPersistence()
    persistence.save_row(pending_row("Haus"))
    store = make_store(folder, persistence, FakeSyncBackend([NO_CHANGES, NO_CHANGES]))
    await store.open()
    try:
        key = WordKey("en", "Haus")
        assert persistence.row(key).reached_ankiweb is False
        await store.sync_now()
        assert persistence.row(key).reached_ankiweb is True
        assert persistence.row(key).changed_since is False
    finally:
        await store.close()


async def rebootstrapped(tmp_path, persistence):
    backend = FakeSyncBackend([FULL_SYNC])
    store = make_store(tmp_path / "fresh", persistence, backend)
    await store.open()
    return store


async def test_a_fresh_bootstrap_re_adds_the_notes_ankiweb_never_had(tmp_path):
    persistence = MemoryPersistence()
    store, _, _ = await opened(tmp_path / "old", persistence)
    await add(store, persistence, "Haus")
    await store.close()

    fresh = await rebootstrapped(tmp_path, persistence)
    try:
        assert fronts(fresh).count("Haus") == 1
        assert fresh.collection.note_count() == 3
    finally:
        await fresh.close()


async def test_a_fresh_bootstrap_re_adds_nothing_the_reader_deleted_after_ankiweb_had_it(
    tmp_path,
):
    persistence = MemoryPersistence()
    store, _, _ = await opened(tmp_path / "old", persistence)
    key = await add(store, persistence, "Haus")
    await store.sync_now()
    await store.close()
    persistence.save_row(
        replace(
            persistence.row(key),
            fields=pending_row("Haus", translation="house").fields,
            notes_behind=True,
            changed_since=True,
        ),
    )

    fresh = await rebootstrapped(tmp_path, persistence)
    try:
        # AnkiWeb's copy (the fake downloads nothing) lacks them: the reader deleted them.
        assert fresh.collection.note_count() == 0
    finally:
        await fresh.close()


async def test_a_crash_between_bootstrap_and_re_write_re_does_both(tmp_path, monkeypatch):
    persistence = MemoryPersistence()
    store, _, _ = await opened(tmp_path / "old", persistence)
    await add(store, persistence, "Haus")
    await store.close()

    crashing = make_store(tmp_path / "fresh", persistence, FakeSyncBackend([FULL_SYNC]))
    monkeypatch.setattr(crashing, "_rewrite_blocking", lambda: (_ for _ in ()).throw(OSError()))
    with pytest.raises(OSError):
        await crashing.open()
    assert crashing.bootstrap_path.exists()
    monkeypatch.undo()

    backend = FakeSyncBackend([FULL_SYNC])
    again = make_store(tmp_path / "fresh", persistence, backend)
    await again.open()
    try:
        assert backend.full_downloads == [("https://shard/", 42)]
        assert again.collection.note_count() == 3
    finally:
        await again.close()


async def test_a_sync_saves_auth_from_an_executor_thread(folder):
    store, persistence, _ = await opened(folder)
    await store.close()
    assert persistence.save_auth_threads
    assert all(name != "MainThread" for name in persistence.save_auth_threads)


async def test_a_rejected_password_is_not_tried_again_until_it_changes(folder):
    persistence = MemoryPersistence()
    rejected = SyncError("bad password", None, None, None, SyncErrorKind.AUTH)
    backend = FakeSyncBackend([NO_CHANGES], login_error=rejected)
    store = make_store(folder, persistence, backend)
    with pytest.raises(LoginRejectedError):
        await store.open()
    with pytest.raises(LoginRejectedError):
        await store.open()
    assert len(backend.login_calls) == 1

    persistence.password = "corrected"
    backend.login_error = None
    await store.open()
    try:
        assert backend.login_calls[-1] == ("owner@example.com", "corrected", None)
    finally:
        await store.close()


async def test_a_ui_login_without_a_key_asks_to_log_in_again(folder):
    persistence = MemoryPersistence(password=None)
    backend = FakeSyncBackend([NO_CHANGES])
    store = make_store(folder, persistence, backend)
    with pytest.raises(LoginRequiredError):
        await store.open()
    assert backend.login_calls == []


async def test_status_never_logs_in(folder):
    persistence = MemoryPersistence()
    store, _, backend = await opened(folder, persistence)
    try:
        persistence.auth = None
        store._auth = None
        await store.status()
        assert backend.login_calls == [("owner@example.com", "secret", None)]
        assert backend.status_calls == 0
    finally:
        await store.close()


async def test_a_sync_is_scheduled_after_every_open(folder):
    persistence = MemoryPersistence()
    store, _, _ = await opened(folder, persistence)
    await store.close()
    backend = FakeSyncBackend([NO_CHANGES])
    store = make_store(folder, persistence, backend)
    await store.open()
    try:
        await store.wait_for_sync()
        assert len(backend.auths) == 1
    finally:
        await store.close()


async def test_a_word_left_unsynced_by_a_killed_process_reaches_ankiweb_after_reopen(folder):
    persistence = MemoryPersistence()
    store, _, _ = await opened(folder, persistence)
    await add(store, persistence, "Haus")
    store.close_now()  # no sync, as at a process exit

    backend = FakeSyncBackend([NO_CHANGES])
    store = make_store(folder, persistence, backend)
    await store.open()
    try:
        await store.wait_for_sync()
        assert "Haus" in backend.synced_fronts[0]
    finally:
        await store.close()


@pytest.mark.parametrize("media", [[True, False], [True, RuntimeError("media sync failed")]])
async def test_release_syncs_at_once_and_waits_for_the_media_sync(tmp_path, media):
    persistence = MemoryPersistence()
    backend = FakeSyncBackend([NO_CHANGES, NO_CHANGES], media_active=media)
    account = "release-test"

    def factory():
        return make_store(tmp_path / account, persistence, backend)

    store = await registry.store_for(account, factory)
    await add(store, persistence, "Haus")
    await registry.release_store(account)

    assert store.collection is None
    assert "Haus" in backend.synced_fronts[-1]
    assert backend.media_status_calls == 2


async def test_two_accounts_get_two_folders_and_never_share_notes(tmp_path):
    first_persistence = MemoryPersistence("one@example.com")
    second_persistence = MemoryPersistence("two@example.com")
    first, _, _ = await opened(tmp_path / account_id("one@example.com"), first_persistence)
    second, _, _ = await opened(tmp_path / account_id("two@example.com"), second_persistence)
    try:
        await add(first, first_persistence, "Haus")
        assert second.collection.note_count() == 0
        assert account_id("ONE@example.com ") == account_id("one@example.com")
    finally:
        await first.close()
        await second.close()


async def test_concurrent_first_requests_open_once(tmp_path):
    persistence = MemoryPersistence()
    backend = FakeSyncBackend([NO_CHANGES])
    made = []

    def factory():
        store = make_store(tmp_path / "acc", persistence, backend)
        made.append(store)
        return store

    try:
        stores = await asyncio.gather(
            registry.store_for("acc", factory),
            registry.store_for("acc", factory),
        )
        assert stores[0] is stores[1]
        assert len(made) == 1
    finally:
        await registry.close_all()


async def test_a_failed_first_open_is_retried_by_the_next_request(tmp_path):
    persistence = MemoryPersistence()
    backends = [FakeSyncBackend([RuntimeError("offline")]), FakeSyncBackend([NO_CHANGES])]

    def factory():
        return make_store(tmp_path / "acc", persistence, backends.pop(0))

    try:
        with pytest.raises(RuntimeError, match="offline"):
            await registry.store_for("acc", factory)
        assert registry.state("acc")[2] == "offline"
        store = await registry.store_for("acc", factory)
        assert store.collection is not None
        assert registry.state("acc")[2] is None
    finally:
        await registry.close_all()


async def test_a_rejected_password_is_not_retried_by_later_page_views(tmp_path):
    persistence = MemoryPersistence()
    rejected = SyncError("bad password", None, None, None, SyncErrorKind.AUTH)
    backend = FakeSyncBackend([NO_CHANGES], login_error=rejected)

    def factory():
        return make_store(tmp_path / "acc", persistence, backend)

    try:
        for _ in range(3):
            with pytest.raises(LoginRejectedError):
                await registry.store_for("acc", factory)
        assert len(backend.login_calls) == 1

        persistence.password = "corrected"
        backend.login_error = None
        store = await registry.store_for("acc", factory)
        assert store.collection is not None
        assert backend.login_calls[-1] == ("owner@example.com", "corrected", None)
    finally:
        await registry.close_all()


async def test_a_disconnect_while_preparing_leaves_no_open_collection(tmp_path):
    persistence = MemoryPersistence()
    release_open = asyncio.Event()

    backend = FakeSyncBackend([NO_CHANGES, NO_CHANGES])

    def factory():
        store = make_store(tmp_path / "acc", persistence, backend)
        original = store.open

        async def slow_open():
            await release_open.wait()
            await original()

        store.open = slow_open
        return store

    try:
        opening = asyncio.create_task(registry.store_for("acc", factory))
        await asyncio.sleep(0)
        releasing = asyncio.create_task(registry.release_store("acc"))
        await asyncio.sleep(0)
        release_open.set()
        store = await opening
        await releasing
        assert store.collection is None
        assert registry.state("acc")[0] is None
        again = await registry.store_for("acc", factory)
        assert again.collection is not None
    finally:
        await registry.close_all()


async def test_take_ankiweb_copy_deletes_only_the_collection_file(tmp_path):
    persistence = MemoryPersistence()
    backends = [FakeSyncBackend([FULL_SYNC]), FakeSyncBackend([FULL_SYNC])]
    backend = backends[1]

    def factory():
        return make_store(tmp_path / "acc", persistence, backends.pop(0))

    try:
        store = await registry.store_for("acc", factory)
        key = await add(store, persistence, "Haus")
        await store.add_recording(key, b"audio")
        media_dir = Path(store.collection.media.dir())
        media_files = set(media_dir.iterdir())

        fresh = await registry.take_ankiweb_copy("acc", factory)

        assert set(media_dir.iterdir()) == media_files
        assert backend.full_downloads == [("https://shard/", 42)]
        # The word reached AnkiWeb before, so its absence there means the reader deleted it.
        assert fresh.collection.note_count() == 0
    finally:
        await registry.close_all()


def test_media_names_fit_ankis_limit_and_keep_the_hash():
    for term in ("x" * 250, "очень длинная фраза " * 12):
        name = media_name("en", term)
        digest = hashlib.sha1(term.encode(), usedforsecurity=False).hexdigest()[:8]
        assert len(name.encode("utf-8")) <= 120
        assert name.endswith(f"-{digest}.wav")
        name.encode("utf-8").decode("utf-8")


async def test_a_long_phrase_keeps_its_hash_in_the_collection(folder):
    store, persistence, _ = await opened(folder)
    try:
        term = "очень длинная фраза " * 12
        key = await add(store, persistence, term.strip())
        filename = await store.add_recording(key, b"audio")
        assert filename == media_name("en", term.strip())
    finally:
        await store.close()


def test_opening_a_second_collection_on_one_file_is_refused(tmp_path):
    path = tmp_path / "collection.anki2"
    first = Collection(str(path))
    try:
        with pytest.raises(Exception, match="already open"):
            Collection(str(path))
    finally:
        first.close()


async def test_an_empty_account_bootstrap_sets_the_flag_and_status_hides_the_upload(folder):
    persistence = MemoryPersistence()
    backend = FakeSyncBackend([NO_CHANGES], status_required=FULL_UPLOAD)
    store = make_store(folder, persistence, backend)
    await store.open()
    try:
        state = await store.status()
        assert state.full_sync_required is False
        assert state.unsynced_changes is True
    finally:
        await store.close()


async def test_status_after_the_full_sync_error_reports_a_required_one_way_sync(folder):
    persistence = MemoryPersistence()
    backend = FakeSyncBackend([FULL_SYNC, FULL_SYNC])
    store = make_store(folder, persistence, backend, BlockingRetryClock())
    await store.open()
    try:
        await add(store, persistence, "Haus")
        await until_sync_error(store)
        assert (await store.status()).full_sync_required is True
    finally:
        await store.close()


async def test_a_full_sync_error_is_raised_inside_sync_blocking(folder):
    store, _, _ = await opened(folder, backend=FakeSyncBackend([FULL_SYNC]))
    try:
        store.sync_backend = FakeSyncBackend([FULL_SYNC])
        with pytest.raises(FullSyncRequiredError):
            store._sync_blocking(False)
    finally:
        await store.close()


async def test_changes_only_on_ankiweb_are_not_waiting_for_ankiweb(folder):
    backend = FakeSyncBackend([NO_CHANGES], status_required=SyncCollectionResponse.NORMAL_SYNC)
    store, persistence, _ = await opened(folder, backend=backend)
    try:
        await store.wait_for_sync()
        # What a real sync leaves behind: the copy's last change is its last sync.
        store.collection.db.execute("update col set ls = ?", store.collection.mod)

        state = await store.status()
        assert (state.unsynced_changes, state.ankiweb_newer) == (False, True)

        await add(store, persistence, "Hand")
        state = await store.status()
        assert (state.unsynced_changes, state.ankiweb_newer) == (True, False)
    finally:
        await store.close()


class _LoggedCollection:
    def __init__(self, folder: Path) -> None:
        self.path = str(folder / "collection.anki2")

    def sync_login(self, *_args):
        return SyncAuth(hkey="hkey-never-logged", endpoint="http://127.0.0.1:1/")

    def sync_status(self, _auth):
        return SyncCollectionResponse(required=SyncCollectionResponse.NORMAL_SYNC)

    def sync_collection(self, _auth, *, sync_media):  # noqa: ARG002
        raise SyncError("AnkiWeb is down", None, None, None, SyncErrorKind.OTHER)


def test_every_ankiweb_request_is_logged_without_login_or_key(folder, caplog):
    collection = _LoggedCollection(folder)
    backend = PylibSyncBackend()
    caplog.set_level(logging.INFO, logger="lexiflux.anki.sync")

    auth = backend.login(collection, "reader@example.com", "secret-password", "http://127.0.0.1:1/")
    backend.sync_status(collection, auth)
    with pytest.raises(SyncError):
        backend.sync_collection(collection, auth)

    lines = [record.getMessage() for record in caplog.records]
    assert "AnkiWeb [account] login: ok" in "\n".join(lines)
    assert "AnkiWeb [account] sync status: NORMAL_SYNC" in "\n".join(lines)
    assert any(line.startswith("AnkiWeb [account] sync failed") for line in lines)
    for secret in ("reader@example.com", "secret-password", "hkey-never-logged"):
        assert secret not in caplog.text
