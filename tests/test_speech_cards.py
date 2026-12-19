"""A word's recording on its cards: the speech worker, the store and the router together."""

import asyncio
import hashlib
import json
import shutil
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import allure
import pytest
from anki.sync_pb2 import SyncCollectionResponse
from django.db import OperationalError

from lexiflux.anki import loop, registry
from lexiflux.anki.store import NOTE_TYPE_NAME, WordKey, media_name
from lexiflux.speech import paths, recording_cache, worker
from lexiflux.speech.piper_speech import PiperSpeech
from lexiflux.speech.qwen_model import REVISION, QwenModel
from lexiflux.speech.qwen_speech import QwenSpeech
from lexiflux.speech.reference_wav import pcm_wav
from lexiflux.speech.speech_routing import SpeechRouter, configured_speech
from lexiflux.speech.voice_file import configured_voice_file
from lexiflux.speech.voice_provisioning import VoiceProvisioner
from tests.anki_fakes import (
    FakeClock,
    FakeSyncBackend,
    MemoryPersistence,
    make_store,
    pending_row,
    word_fields,
)
from tests.executables import python_program
from tests.speech_fakes import (
    PIPER_AUDIO,
    QWEN_AUDIO,
    FakeInstaller,
    FakeSources,
    FakeVoice,
    piper_program,
    put_voices,
    small_pins,
)

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]

ACCOUNT = "reader@example.com"
GERMAN_AUDIO = pcm_wav(b"\x03\x00" * 48, 24_000)
NO_CHANGES = SyncCollectionResponse.NO_CHANGES
FULL_SYNC = SyncCollectionResponse.FULL_SYNC


class Account:
    """One AnkiWeb account's store, open on the Anki loop with the real speech worker."""

    def __init__(self, folder: Path, persistence=None, backend=None, clock=None) -> None:
        self.folder = folder
        self.persistence = persistence or MemoryPersistence()
        self.backend = backend or FakeSyncBackend([NO_CHANGES])
        self.clock = clock or FakeClock()

    def factory(self, backend=None):
        return make_store(
            self.folder,
            self.persistence,
            backend or self.backend,
            self.clock,
            recorder=worker.Recorder(ACCOUNT),
        )

    def open(self):
        return loop.run(registry.store_for(ACCOUNT, self.factory), timeout=30)

    @property
    def store(self):
        return registry.state(ACCOUNT)[0]

    def add(self, term: str, *, language: str = "en", translation: str = "translation") -> WordKey:
        row = pending_row(term, language=language, translation=translation, deck=f"Deck {language}")
        self.persistence.save_row(row)
        loop.run(self.open().write_word(row.key), timeout=30)
        return row.key

    def translate(self, key: WordKey, translation: str) -> None:
        """A later translation of the word, as a history update records it."""
        row = self.persistence.row(key)
        fields = word_fields(key.term, translation)
        self.persistence.save_row(replace(row, fields=fields, notes_behind=True))
        loop.run(self.open().write_word(key), timeout=30)

    def notes(self, key: WordKey) -> list[tuple[str, str]]:
        store = self.open()

        async def read():
            async with store._lock:
                result = []
                for note_id in self.persistence.row(key).note_ids:
                    note = store.collection.get_note(note_id)
                    result.append((note["Front"], note["Back"]))
                return result

        return loop.run(read(), timeout=30)

    def media(self, name: str) -> bytes:
        return (Path(self.open().collection.media.dir()) / name).read_bytes()

    def recording(self, key: WordKey) -> str:
        return self.persistence.row(key).recording

    def run(self, coro):
        return loop.run(coro, timeout=30)


def drain() -> None:
    assert worker.WORKER.drain(30), "the speech worker did not finish"


def settle(account: Account) -> None:
    """Let the debounced syncs and the passes they run finish, with any job a pass queued."""
    for _ in range(5):
        drain()
        account.run(account.open().wait_for_sync())
    drain()


def carries(notes: list[tuple[str, str]], filename: str) -> list[bool]:
    tag = f" [sound:{filename}]"
    word_first, blank, translation_first = notes
    return [
        word_first[0].endswith(tag) and tag not in word_first[1],
        blank[1].endswith(tag) and tag not in blank[0],
        translation_first[1].endswith(tag) and tag not in translation_first[0],
    ]


@pytest.fixture
def voices(monkeypatch):
    """Fake Piper and Qwen voices behind phrase-gym's router, made anew for every job."""
    state = SimpleNamespace(calls=[])
    state.piper = FakeVoice("Piper", state.calls)
    state.qwen = None
    state.routers = 0

    def factory() -> SpeechRouter:
        state.routers += 1
        return SpeechRouter(state.piper, state.qwen)

    monkeypatch.setattr(worker, "router_factory", factory)
    return state


@pytest.fixture
def account(tmp_path) -> Account:
    return Account(tmp_path / "account")


def syntheses(state) -> list[tuple[str, str]]:
    return [call for call in state.calls if not call[0].endswith("setup")]


def test_a_words_three_notes_carry_one_recording_after_its_job(account, voices):
    key = account.add("Hand")
    drain()

    filename = account.recording(key)
    assert filename == media_name("en", "Hand")
    assert carries(account.notes(key), filename) == [True, True, True]
    assert account.media(filename) == PIPER_AUDIO
    assert syntheses(voices) == [("Piper", "Hand")]
    # The stored fields never hold the tag.
    assert "[sound:" not in str(account.persistence.row(key).fields)


def test_a_translation_change_keeps_the_recording(account, voices):
    key = account.add("Hand", translation="рука")
    drain()
    filename = account.recording(key)

    account.translate(key, "кисть")
    drain()

    notes = account.notes(key)
    assert notes[0][1].startswith("кисть<br><br>")
    assert carries(notes, filename) == [True, True, True]
    assert account.recording(key) == filename
    assert len(syntheses(voices)) == 1


def test_a_language_without_a_voice_gets_cards_without_audio_and_never_asks_the_router(
    account, voices
):
    key = account.add("main", language="am")
    drain()
    account.run(account.open().write_pending())
    drain()

    assert len(account.notes(key)) == 3
    assert "[sound:" not in str(account.notes(key))
    assert voices.routers == 0
    assert voices.calls == []


def test_an_english_lookup_on_an_intel_mac_never_asks_the_router(account, voices, monkeypatch):
    monkeypatch.setattr(
        worker,
        "supported_platform",
        lambda: worker.platform_supported("darwin", "x86_64", "15.1", ""),
    )
    key = account.add("Hand")
    account.run(account.open().write_pending())
    drain()

    assert account.recording(key) == ""
    assert voices.routers == 0


@pytest.mark.parametrize(
    ("system", "machine", "version", "libc", "supported"),
    [
        ("darwin", "arm64", "14.0", "", True),
        ("darwin", "arm64", "13.7", "", False),
        ("darwin", "x86_64", "15.1", "", False),
        ("linux", "x86_64", "", "glibc", True),
        ("linux", "aarch64", "", "glibc", True),
        ("linux", "x86_64", "", "", False),
        ("win32", "AMD64", "", "", True),
        ("win32", "ARM64", "", "", False),
    ],
)
def test_speech_runs_only_where_phrase_gyms_pinned_wheels_exist(
    monkeypatch, system, machine, version, libc, supported
):
    assert worker.platform_supported(system, machine, version, libc) is supported
    monkeypatch.setattr(worker, "supported_platform", lambda: supported)
    assert worker.has_voice("en") is supported
    assert worker.has_voice("am") is False


def test_a_word_whose_notes_the_reader_deleted_is_not_recorded(account, voices):
    voices.piper.failure = "setup"
    key = account.add("Hand")
    settle(account)
    store = account.open()

    async def delete_notes():
        async with store._lock:
            store.collection.remove_notes(list(account.persistence.row(key).note_ids))

    account.run(delete_notes())
    voices.piper.failure = ""
    calls = len(voices.calls)
    account.run(store.write_pending())
    drain()

    assert account.recording(key) == ""
    assert len(voices.calls) == calls


def test_a_blocked_provisioning_delays_neither_status_nor_card_writes(account, voices):
    gate = threading.Event()
    voices.piper.setup_gate = gate
    try:
        first = account.add("Hand")
        deadline = time.monotonic() + 10
        while not voices.calls and time.monotonic() < deadline:
            time.sleep(0.01)
        assert voices.calls == [("Piper setup", "en")]

        started = time.monotonic()
        second = account.add("Fuß")
        status = account.run(account.open().status())
        assert time.monotonic() - started < 5
        assert len(account.notes(second)) == 3
        assert status.enabled
    finally:
        gate.set()
    drain()
    assert account.recording(first) and account.recording(second)


def test_a_dictionary_lookup_then_the_llm_update_gives_one_synthesis(account, voices):
    gate = threading.Event()
    voices.piper.speak_gate = gate
    try:
        key = account.add("Hand", translation="рука (dictionary)")
        deadline = time.monotonic() + 10
        while ("Piper", "Hand") not in voices.calls and time.monotonic() < deadline:
            time.sleep(0.01)
        account.translate(key, "рука")
    finally:
        gate.set()
    drain()

    assert syntheses(voices) == [("Piper", "Hand")]
    notes = account.notes(key)
    assert notes[0][1].startswith("рука<br><br>")
    assert carries(notes, account.recording(key)) == [True, True, True]


def test_a_pass_between_synthesis_and_hand_off_records_the_word_once(account, voices):
    gate = threading.Event()
    voices.piper.speak_gate = gate
    try:
        key = account.add("Hand")
        deadline = time.monotonic() + 10
        while ("Piper", "Hand") not in voices.calls and time.monotonic() < deadline:
            time.sleep(0.01)
        account.run(account.open().write_pending())
    finally:
        gate.set()
    drain()
    account.run(account.open().write_pending())
    drain()

    assert syntheses(voices) == [("Piper", "Hand")]
    assert account.recording(key) == media_name("en", "Hand")


def test_two_lookups_at_once_are_synthesized_one_at_a_time(account, monkeypatch):
    active = []
    peak = []

    class Voice:
        async def provide_voice(self, _language):
            async def speak(_text):
                active.append(1)
                peak.append(len(active))
                await asyncio.sleep(0.05)
                active.pop()
                return PIPER_AUDIO

            return speak

    monkeypatch.setattr(worker, "router_factory", lambda: SpeechRouter(Voice()))
    keys = []
    threads = [
        threading.Thread(target=lambda term=term: keys.append(account.add(term)))
        for term in ("Hand", "Fuß")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    drain()

    assert max(peak) == 1
    assert all(account.recording(key) for key in keys)


def test_a_failed_provisioning_is_retried_by_the_next_job_of_that_language(account, voices):
    voices.piper.failure = "setup"
    first = account.add("Hand")
    settle(account)
    assert account.recording(first) == ""
    assert "[sound:" not in str(account.notes(first))

    voices.piper.failure = ""
    second = account.add("Fuß")
    drain()
    assert account.recording(second)
    account.run(account.open().write_pending())
    drain()

    assert carries(account.notes(first), account.recording(first)) == [True, True, True]


def test_a_synthesis_failure_leaves_cards_silent_until_a_later_success(account, voices):
    voices.piper.failure = "synthesis"
    key = account.add("Hand")
    settle(account)
    assert account.recording(key) == ""
    assert "[sound:" not in str(account.notes(key))

    voices.piper.failure = ""
    account.run(account.open().write_pending())
    drain()

    assert carries(account.notes(key), account.recording(key)) == [True, True, True]


def test_qwen_setup_failing_once_gives_the_next_english_word_qwen(account, voices):
    voices.qwen = FakeVoice("Qwen", voices.calls, QWEN_AUDIO, "setup", failures=1)
    first = account.add("hand")
    drain()
    second = account.add("foot")
    drain()

    assert account.media(account.recording(first)) == PIPER_AUDIO
    assert account.media(account.recording(second)) == QWEN_AUDIO


def test_english_and_german_hand_each_play_their_own_recording(account, voices):
    voices.qwen = FakeVoice("Qwen", voices.calls, QWEN_AUDIO)
    english = account.add("Hand", language="en", translation="рука")
    drain()
    voices.qwen.audio = GERMAN_AUDIO
    german = account.add("Hand", language="de", translation="рука")
    drain()
    account.translate(english, "кисть")
    account.translate(german, "ладонь")
    drain()

    english_file, german_file = account.recording(english), account.recording(german)
    assert english_file.startswith("lexiflux-en-hand-")
    assert german_file.startswith("lexiflux-de-hand-")
    assert carries(account.notes(english), english_file) == [True, True, True]
    assert carries(account.notes(german), german_file) == [True, True, True]
    assert account.media(english_file) == QWEN_AUDIO
    assert account.media(german_file) == GERMAN_AUDIO


@pytest.mark.parametrize("phrase", ["x" * 250, ("очень длинная фраза " * 12).strip()])
def test_a_long_phrase_gets_a_short_recording_name_with_its_hash(account, voices, phrase):
    key = account.add(phrase)
    drain()

    filename = account.recording(key)
    digest = hashlib.sha1(phrase.encode(), usedforsecurity=False).hexdigest()[:8]
    assert len(filename.encode("utf-8")) <= 120
    assert filename.endswith(f"-{digest}.wav")
    assert carries(account.notes(key), filename) == [True, True, True]


def test_a_database_reset_takes_over_the_notes_with_their_tag_and_records_nothing(account, voices):
    key = account.add("Hand")
    settle(account)
    filename = account.recording(key)
    note_ids = account.persistence.row(key).note_ids

    account.persistence.word_rows.clear()
    again = account.add("Hand")
    drain()

    assert account.persistence.row(again).note_ids == note_ids
    assert account.recording(again) == filename
    assert carries(account.notes(again), filename) == [True, True, True]
    assert len(syntheses(voices)) == 1


def test_a_taken_over_phrase_keeps_the_name_anki_shortened(account, voices):
    phrase = ("a very long phrase " * 10).strip()
    voices.piper.failure = "setup"
    key = account.add(phrase)
    settle(account)
    shortened = f"lexiflux-en-{'a-very-long-phrase-' * 5}".rstrip("-")[:116] + ".wav"
    store = account.open()

    async def tag_like_an_old_export():
        async with store._lock:
            for index, note_id in enumerate(account.persistence.row(key).note_ids):
                note = store.collection.get_note(note_id)
                name = "Front" if index == 0 else "Back"
                note[name] = f"{note[name]} [sound:{shortened}]"
                store.collection.update_note(note)

    account.run(tag_like_an_old_export())
    settle(account)
    account.persistence.word_rows.clear()
    calls = len(voices.calls)

    again = account.add(phrase)
    drain()

    assert account.recording(again) == shortened
    assert len(voices.calls) == calls


def test_take_ankiwebs_copy_re_adds_a_never_reached_words_notes_with_their_tag(
    account, voices, monkeypatch
):
    monkeypatch.setattr(account.persistence, "mark_synced", lambda _started_at: None)
    key = account.add("Hand")
    drain()
    filename = account.recording(key)

    fresh = account.run(
        registry.take_ankiweb_copy(ACCOUNT, lambda: account.factory(FakeSyncBackend([FULL_SYNC]))),
    )
    drain()

    assert fresh is account.store
    assert carries(account.notes(key), filename) == [True, True, True]
    assert len(syntheses(voices)) == 1


def test_a_disconnect_while_a_job_runs_leaves_no_collection_and_a_reconnect_records(
    account, voices
):
    gate = threading.Event()
    voices.piper.speak_gate = gate
    try:
        key = account.add("Hand")
        deadline = time.monotonic() + 10
        while ("Piper", "Hand") not in voices.calls and time.monotonic() < deadline:
            time.sleep(0.01)
        account.run(registry.release_store(ACCOUNT))
    finally:
        gate.set()
    drain()

    assert registry.state(ACCOUNT)[0] is None
    assert account.recording(key) == ""

    voices.piper.speak_gate = None
    account.open()
    drain()

    assert carries(account.notes(key), account.recording(key)) == [True, True, True]


def test_a_recording_arriving_while_the_note_type_is_broken_is_tagged_once_fixed(account, voices):
    gate = threading.Event()
    voices.piper.speak_gate = gate
    store = account.open()

    async def change_note_type(add: bool):
        async with store._lock:
            models = store.collection.models
            model = models.by_name(NOTE_TYPE_NAME)
            if add:
                models.add_field(model, models.new_field("Extra"))
            else:
                models.remove_field(model, model["flds"][-1])
            models.update_dict(model)

    try:
        key = account.add("Hand")
        account.run(change_note_type(add=True))
    finally:
        gate.set()
    drain()

    filename = account.recording(key)
    assert filename
    assert account.persistence.row(key).notes_behind
    assert "[sound:" not in str(account.notes(key))

    account.run(change_note_type(add=False))
    account.run(store.write_pending())

    assert carries(account.notes(key), filename) == [True, True, True]


def test_an_add_after_a_long_idle_syncs_at_once_and_the_recording_on_the_next_tick(
    tmp_path, voices
):
    class MediaBackend(FakeSyncBackend):
        def sync_collection(self, collection, auth):
            self.media_at_sync = getattr(self, "media_at_sync", [])
            self.media_at_sync.append(
                sorted(p.name for p in Path(collection.media.dir()).iterdir())
            )
            return super().sync_collection(collection, auth)

    clock = FakeClock()
    backend = MediaBackend([NO_CHANGES])
    account = Account(tmp_path / "account", backend=backend, clock=clock)
    store = account.open()
    account.run(store.wait_for_sync())
    clock.now += 6 * 60
    gate = threading.Event()
    voices.piper.speak_gate = gate
    try:
        key = account.add("Hand")
        account.run(store.wait_for_sync())
        assert backend.synced_fronts[-1] == ["A __(translation)___ here.", "Hand", "translation"]
    finally:
        gate.set()
    drain()
    account.run(store.wait_for_sync())

    filename = account.recording(key)
    assert f"Hand [sound:{filename}]" in backend.synced_fronts[-1]
    assert filename in backend.media_at_sync[-1]
    assert clock.delays[-1] == pytest.approx(5 * 60)


def test_a_failed_hand_off_never_stops_the_worker_and_the_next_pass_records_it(
    account, voices, monkeypatch
):
    original = account.persistence.save_row
    failed = []
    locked = [True]

    def locked_for_hand(row):
        if row.recording and row.key.term == "Hand" and locked[0]:
            failed.append(row.key)
            raise OperationalError("database is locked")
        original(row)

    monkeypatch.setattr(account.persistence, "save_row", locked_for_hand)
    first = account.add("Hand")
    second = account.add("Fuß")
    settle(account)

    assert failed[0] == first
    assert account.recording(first) == ""
    assert account.recording(second)

    locked[0] = False
    account.run(account.open().write_pending())
    drain()

    assert carries(account.notes(first), account.recording(first)) == [True, True, True]


def test_a_cached_recording_reaches_the_cards_without_synthesis(account, voices):
    recording_cache.write("en", "window", QWEN_AUDIO)
    key = account.add("window")
    drain()

    filename = account.recording(key)
    assert carries(account.notes(key), filename) == [True, True, True]
    assert account.media(filename) == QWEN_AUDIO
    assert voices.calls == []


def test_a_recording_is_cached_once_made(account, voices):
    voices.qwen = FakeVoice("Qwen", voices.calls, QWEN_AUDIO)
    account.add("table")
    drain()

    assert recording_cache.read("en", "table") == QWEN_AUDIO


def test_a_lost_hand_off_costs_no_second_synthesis(account, voices):
    gate = threading.Event()
    voices.piper.speak_gate = gate
    try:
        key = account.add("Hand")
        deadline = time.monotonic() + 10
        while ("Piper", "Hand") not in voices.calls and time.monotonic() < deadline:
            time.sleep(0.01)
        account.run(registry.release_store(ACCOUNT))
    finally:
        gate.set()
    drain()
    assert account.recording(key) == ""

    voices.piper.speak_gate = None
    account.open()
    settle(account)

    assert syntheses(voices) == [("Piper", "Hand")]
    assert carries(account.notes(key), account.recording(key)) == [True, True, True]


def test_an_unwritable_cache_still_records(account, voices):
    recording_cache.recordings_dir().parent.mkdir(parents=True, exist_ok=True)
    recording_cache.recordings_dir().write_bytes(b"not a folder")
    key = account.add("Hand")
    drain()

    filename = account.recording(key)
    assert carries(account.notes(key), filename) == [True, True, True]
    assert account.media(filename) == PIPER_AUDIO
    assert recording_cache.read("en", "Hand") is None


# Provisioning through the worker: phrase-gym's provisioner with fake sources.


def provisioned_router(sources, installer=None):
    def factory() -> SpeechRouter:
        voice_file = configured_voice_file()
        provisioner = VoiceProvisioner(
            voice_file,
            installer=installer or FakeInstaller(),
            downloader=sources,
            announce=lambda _line: None,
        )
        return SpeechRouter(PiperSpeech(voice_file, provisioner=provisioner))

    return factory


def test_an_english_then_a_german_job_keep_both_voice_entries(account, monkeypatch):
    content = small_pins(monkeypatch)
    monkeypatch.setattr(worker, "router_factory", provisioned_router(FakeSources(content)))
    english = account.add("hand")
    drain()
    german = account.add("Hand", language="de")
    drain()

    assert account.recording(english) and account.recording(german)
    document = json.loads(configured_voice_file().read_text(encoding="utf-8"))
    assert set(document["voices"]) == {"en", "de"}


def shared_folders(tmp_path: Path, monkeypatch, content, languages=("de",)) -> tuple[Path, Path]:
    cache, data = tmp_path / "pg-cache", tmp_path / "pg-data"
    put_voices(cache, content, languages)
    piper_program(data / "piper-1.8.0" / "bin" / "python")
    monkeypatch.setenv(paths.SHARED_CACHE_ENV, str(cache))
    monkeypatch.setenv(paths.SHARED_DATA_ENV, str(data))
    return cache, data


def test_shared_runtime_and_voices_record_a_german_word_without_building_anything(
    account, tmp_path, monkeypatch
):
    content = small_pins(monkeypatch)
    _cache, data = shared_folders(tmp_path, monkeypatch, content)
    monkeypatch.setattr(worker, "router_factory", configured_speech)
    assert not (tmp_path / ".speech" / "tmp").exists()

    key = account.add("Hand", language="de")
    drain()

    assert account.recording(key)
    assert account.media(account.recording(key)).startswith(b"RIFF")
    own = tmp_path / ".speech" / "data"
    assert not (own / "piper-1.8.0").exists()
    assert not (own / "python").exists()
    assert not (tmp_path / ".speech" / "cache").exists()
    document = json.loads(configured_voice_file().read_text(encoding="utf-8"))
    assert document["executable"] == str(data / "piper-1.8.0" / "bin" / "python")


def test_a_shared_voice_removed_while_lexiflux_runs_is_provisioned_into_its_own_folder(
    account, tmp_path, monkeypatch
):
    content = small_pins(monkeypatch)
    cache, _data = shared_folders(tmp_path, monkeypatch, content)
    sources = FakeSources(content)
    monkeypatch.setattr(worker, "router_factory", provisioned_router(sources))
    first = account.add("Hand", language="de")
    drain()
    assert account.recording(first)
    assert sources.fetched == []

    shutil.rmtree(cache / "voices")
    second = account.add("Fuß", language="de")
    drain()

    assert account.recording(second)
    own = tmp_path / ".speech" / "cache" / "voices"
    assert sources.fetched and all(path.is_relative_to(own) for path in sources.fetched)
    assert not (cache / "voices").exists()


def test_a_removed_shared_qwen_model_is_provisioned_into_speech_and_not_recreated(
    account, tmp_path, monkeypatch
):
    model_files = {"config.json": b"config", "model.safetensors": b"weights"}
    manifest = tmp_path / "model.json"
    manifest.write_text(
        json.dumps(
            {
                name: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                for name, data in model_files.items()
            },
        ),
        encoding="utf-8",
    )
    shared = tmp_path / "pg-cache" / f"qwen-{REVISION}"
    for name, data in model_files.items():
        (shared / name).parent.mkdir(parents=True, exist_ok=True)
        (shared / name).write_bytes(data)
    monkeypatch.setenv(paths.SHARED_CACHE_ENV, str(tmp_path / "pg-cache"))
    fetched: list[Path] = []

    def fetch(file, destination: Path) -> None:
        fetched.append(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(model_files[destination.name])

    speaker = python_program(
        tmp_path / "qwen-runtime" / "bin" / "python",
        "import sys\nsys.stdout.buffer.write(b'\\x01\\x00' * 48)\n",
    )
    models: list[Path] = []

    class Runtime:
        async def provide(self) -> Path:
            return speaker

    def factory() -> SpeechRouter:
        model = QwenModel(manifest=manifest, fetch=fetch)
        models.append(model.provide())
        return SpeechRouter(FakeVoice("Piper", []), QwenSpeech(Runtime(), model))

    monkeypatch.setattr(worker, "router_factory", factory)
    first = account.add("hand")
    drain()
    assert account.media(account.recording(first)).startswith(b"RIFF")
    assert models == [shared]
    assert fetched == []

    shutil.rmtree(tmp_path / "pg-cache")
    second = account.add("foot")
    drain()

    own = tmp_path / ".speech" / "cache" / f"qwen-{REVISION}"
    assert models[-1] == own
    assert fetched
    assert account.media(account.recording(second)).startswith(b"RIFF")
    assert not (tmp_path / "pg-cache").exists()
