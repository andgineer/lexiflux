"""Recordings against a local anki.syncserver: no network, the server started by the test."""

import asyncio
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import allure
import pytest
from anki.collection import Collection

from lexiflux.anki import loop, registry
from lexiflux.anki.notes import media_name
from lexiflux.anki.store import AnkiStore
from lexiflux.anki.sync import PylibSyncBackend
from lexiflux.speech import worker
from lexiflux.speech.speech_routing import SpeechRouter
from tests.anki_fakes import FakeClock, MemoryPersistence, pending_row
from tests.speech_fakes import PIPER_AUDIO, FakeVoice

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]

ACCOUNT = "user"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    port = free_port()
    base = tmp_path / "srv"
    environment = {
        **os.environ,
        "SYNC_BASE": str(base),
        "SYNC_HOST": "127.0.0.1",
        "SYNC_PORT": str(port),
        "SYNC_USER1": "user:pw",
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "anki.syncserver"],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                if time.monotonic() > deadline or process.poll() is not None:
                    raise
                time.sleep(0.1)
        yield SimpleNamespace(endpoint=f"http://127.0.0.1:{port}/", media=base / "user" / "media")
    finally:
        process.terminate()
        process.wait(10)


@pytest.fixture
def voices(monkeypatch):
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        worker,
        "router_factory",
        lambda: SpeechRouter(FakeVoice("Piper", calls)),
    )
    return calls


class Account:
    def __init__(self, folder: Path, server) -> None:
        self.folder = folder
        self.persistence = MemoryPersistence(username="user", password=None)
        login_dir = folder.parent / "login"
        login_dir.mkdir(parents=True)
        collection = Collection(str(login_dir / "login.anki2"))
        try:
            auth = PylibSyncBackend().login(collection, "user", "pw", server.endpoint)
        finally:
            collection.close()
        self.persistence.save_auth(auth)

    def factory(self, *, debounce_forever: bool = False) -> AnkiStore:
        clock = FakeClock()
        return AnkiStore(
            self.folder,
            self.persistence,
            clock=clock,
            sleep=_forever if debounce_forever else clock.sleep,
            recorder=worker.Recorder(ACCOUNT),
        )

    def open(self) -> AnkiStore:
        return loop.run(registry.store_for(ACCOUNT, self.factory), timeout=60)

    def add(self, term: str):
        row = pending_row(term)
        self.persistence.save_row(row)
        loop.run(self.open().write_word(row.key), timeout=60)
        return row.key

    def run(self, coro):
        return loop.run(coro, timeout=120)


def drain() -> None:
    assert worker.WORKER.drain(60), "the speech worker did not finish"


def server_has(server, name: str) -> bool:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if (server.media / name).is_file():
            return True
        time.sleep(0.2)
    return False


@pytest.fixture
def account(tmp_path, server) -> Account:
    return Account(tmp_path / "account", server)


def test_released_right_after_a_lookup_the_server_has_the_one_recording(account, server, voices):
    key = account.add("Hand")
    drain()
    filename = account.persistence.row(key).recording
    assert filename == media_name("en", "Hand")

    account.run(registry.release_store(ACCOUNT))

    assert (server.media / filename).read_bytes() == PIPER_AUDIO
    assert [path.name for path in server.media.iterdir()] == [filename]
    assert voices == [("Piper setup", "en"), ("Piper", "Hand")]


def test_a_media_upload_a_close_cut_off_is_uploaded_after_the_next_open(account, server, voices):
    key = account.add("Hand")
    drain()
    store = account.open()
    account.run(store.wait_for_sync())
    account.run(store.sync_now())
    account.run(registry.close_all())

    store = account.open()
    account.run(store.wait_for_sync())
    account.run(store.wait_for_media_sync())

    assert server_has(server, account.persistence.row(key).recording)
    assert len([call for call in voices if call[0] == "Piper"]) == 1


def test_take_ankiwebs_copy_uploads_a_never_reached_rows_recording_without_recording_again(
    account, server, voices
):
    # The word never reaches AnkiWeb: the debounced sync after its write never comes.
    store = account.run(
        registry.store_for(ACCOUNT, lambda: account.factory(debounce_forever=True)),
    )
    key = account.add("Hand")
    drain()
    filename = account.persistence.row(key).recording
    assert filename
    assert store.collection is not None
    assert not (server.media / filename).exists()

    fresh = account.run(registry.take_ankiweb_copy(ACCOUNT, account.factory))
    account.run(fresh.wait_for_sync())
    account.run(fresh.sync_now())
    account.run(fresh.wait_for_media_sync())
    drain()

    assert server_has(server, filename)
    assert len([call for call in voices if call[0] == "Piper"]) == 1


async def _forever(_delay: float) -> None:
    await asyncio.Event().wait()
