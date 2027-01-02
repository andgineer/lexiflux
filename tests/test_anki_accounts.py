import logging
import threading
import time
from pathlib import Path
from uuid import uuid4

import allure
import pytest
from anki.errors import SyncError, SyncErrorKind
from anki.sync_pb2 import SyncCollectionResponse
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from lexiflux.anki import accounts, loop, registry
from lexiflux.language import broker, key_store
from lexiflux.models import AnkiWebAccount, AnkiWebConnection
from lexiflux.views import anki_views
from tests.anki_fakes import FakeSyncBackend

# The store's persistence reads the database from the Anki loop's executor threads.
pytestmark = [
    pytest.mark.usefixtures("jobs_in_the_request"),
    pytest.mark.django_db(transaction=True),
    allure.epic("Instant Anki"),
    allure.feature("AnkiWeb login"),
]

PASSWORD = "pw-very-secret-1"  # noqa: S105 - a test value.
ENV_PASSWORD = "env-secret-pw-2"  # noqa: S105 - a test value.


@pytest.fixture
def fake(monkeypatch) -> FakeSyncBackend:
    backend = FakeSyncBackend([])
    monkeypatch.setattr(accounts, "sync_backend", lambda: backend)
    return backend


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    path = tmp_path / ".env"

    def write(user: str, password: str) -> None:
        path.write_text(
            f"LEXIFLUX_ANKIWEB_USER={user}\nLEXIFLUX_ANKIWEB_PASSWORD={password}\n",
            encoding="utf-8",
        )

    monkeypatch.setattr(accounts, "anki_env_file", lambda: path)
    return write


def make_user(name: str):
    return get_user_model().objects.create_user(
        username=name,
        email=f"{name}@example.com",
        password="x",
        is_approved=True,
    )


@pytest.fixture
def alice():
    return make_user("alice")


@pytest.fixture
def bob():
    return make_user("bob")


def client_of(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


def send(client: Client, name: str, job_id: str | None = None, **body):
    """The answer after the job, unless it is in the background."""
    body = {"id": job_id or str(uuid4()), **body}
    return client.post(reverse(name), body, content_type="application/json")


def connect(client: Client, username: str, password: str = PASSWORD, job_id: str | None = None):
    return send(client, "anki_connect", job_id, username=username, password=password)


def wait_open(account: str):
    return loop.run(registry.store_for(account, accounts.make_store(account)), timeout=30)


def page(client: Client):
    response = client.get(reverse("api_anki"))
    assert response.status_code == 200
    return response


def text(response) -> str:
    return response.content.decode()


def test_connect_keeps_only_the_key_and_endpoint(alice, fake, caplog):
    with caplog.at_level(logging.DEBUG):
        response = connect(client_of(alice), "Alice@Example.com")
        wait_open("alice@example.com")

    assert response.json()["login"] == "Alice@Example.com"
    assert response.json()["work"]["warning"] is None
    assert fake.login_calls[0] == ("Alice@Example.com", PASSWORD, None)
    connection = AnkiWebConnection.objects.get(user=alice)
    assert connection.account.username == "alice@example.com"
    assert key_store.decrypt(connection.encrypted_key, accounts.ANKIWEB_SALT) == "persisted-key"
    stored = [
        *AnkiWebConnection.objects.values_list(),
        *AnkiWebAccount.objects.values_list(),
    ]
    assert PASSWORD not in repr(stored)
    assert PASSWORD not in caplog.text


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (SyncError("no", None, None, None, SyncErrorKind.AUTH), "AnkiWeb rejected this e-mail"),
        (OSError("connection refused"), "Could not reach AnkiWeb: connection refused"),
        (SyncError("timeout", None, None, None, SyncErrorKind.OTHER), "Could not reach AnkiWeb"),
    ],
)
def test_a_failed_login_says_why_in_plain_words(alice, fake, error, message):
    fake.login_error = error

    response = connect(client_of(alice), "alice@example.com")

    assert response.json()["work"]["state"] == "failed"
    assert message in response.json()["work"]["error"]
    assert not AnkiWebConnection.objects.exists()


def test_the_login_workspace_is_inside_lexiflux_anki_folder_and_removed(alice, fake, tmp_path):
    connect(client_of(alice), "alice@example.com")
    wait_open("alice@example.com")

    home = registry.ANKI_HOME
    assert home == tmp_path / ".anki"
    assert [path.name for path in home.iterdir()] == [accounts.account_id("alice@example.com")]


def test_disconnect_syncs_closes_and_forgets_the_key(alice, fake):
    client = client_of(alice)
    connect(client, "alice@example.com")
    store = wait_open("alice@example.com")
    syncs = fake.calls.count("sync")

    response = send(client, "anki_disconnect")

    assert (response.json()["login"], response.json()["work"]["warning"]) == (None, None)
    assert fake.calls.count("sync") == syncs + 1
    assert store.collection is None
    assert store._sync_task is None
    assert registry.state("alice@example.com")[0] is None
    assert not AnkiWebConnection.objects.exists()
    assert AnkiWebAccount.objects.filter(username="alice@example.com").exists()
    assert accounts.folder_of("alice@example.com").joinpath("collection.anki2").exists()
    assert page(client).json()["login"] is None


def test_a_disconnect_says_when_its_last_sync_failed(alice, fake):
    client = client_of(alice)
    connect(client, "alice@example.com")
    wait_open("alice@example.com")
    fake.required.append(RuntimeError("AnkiWeb is down"))

    response = send(client, "anki_disconnect")

    assert response.json()["work"]["warning"] == (
        "Disconnected, but the last sync failed: AnkiWeb is down"
    )
    assert not AnkiWebConnection.objects.exists()


def test_switching_accounts_says_when_the_left_accounts_last_sync_failed(alice, fake):
    client = client_of(alice)
    connect(client, "first@example.com")
    wait_open("first@example.com")
    fake.required.append(RuntimeError("AnkiWeb is down"))

    response = connect(client, "second@example.com")

    assert response.json()["login"] == "second@example.com"
    assert response.json()["work"]["warning"] == (
        "The last sync of the previous account failed: AnkiWeb is down"
    )
    wait_open("second@example.com")


def stored_key() -> str | None:
    connection = AnkiWebConnection.objects.get()
    return key_store.decrypt(connection.encrypted_key, accounts.ANKIWEB_SALT)


@pytest.mark.parametrize("last_sync_error", [None, RuntimeError("the old key is refused")])
def test_logging_in_again_replaces_the_key(alice, fake, last_sync_error):
    client = client_of(alice)
    connect(client, "alice@example.com")
    wait_open("alice@example.com")
    fake.login_key = "second-key"
    if last_sync_error:
        fake.required.append(last_sync_error)

    response = connect(client, "Alice@example.com")
    loop.run(wait_open("alice@example.com").sync_now(), timeout=30)

    assert response.json()["work"]["state"] == "done"
    assert response.json()["work"]["warning"] is None
    assert fake.auths[-1].hkey == "second-key"
    assert stored_key() == "second-key"


def test_a_status_request_during_the_login_does_not_bring_the_old_key_back(
    alice, fake, monkeypatch
):
    client = client_of(alice)
    connect(client, "alice@example.com")
    wait_open("alice@example.com")
    fake.login_key = "second-key"
    sync, encrypt = fake.sync_collection, key_store.encrypt
    states = []

    def asked_meanwhile(collection, auth):
        if not states:
            states.append(accounts.status_of("alice@example.com")[0])
        return sync(collection, auth)

    def slow_to_save(text, salt):
        if text == "second-key":
            time.sleep(0.5)
        return encrypt(text, salt)

    fake.sync_collection = asked_meanwhile
    monkeypatch.setattr(key_store, "encrypt", slow_to_save)

    connect(client, "alice@example.com")
    loop.run(wait_open("alice@example.com").sync_now(), timeout=30)

    assert states == ["preparing"]
    assert fake.auths[-1].hkey == "second-key"
    assert stored_key() == "second-key"


def test_another_users_connection_is_invisible(alice, bob, fake):
    connect(client_of(alice), "alice@example.com")
    wait_open("alice@example.com")

    response = page(client_of(bob))

    assert response.json()["login"] is None
    assert "alice@example.com" not in text(response)


def test_an_account_another_user_holds_is_refused_without_a_login(alice, bob, fake):
    connect(client_of(alice), "alice@example.com")
    wait_open("alice@example.com")

    response = connect(client_of(bob), "ALICE@example.com")

    assert "connected to another lexiflux user" in text(response)
    assert len(fake.login_calls) == 1
    assert not AnkiWebConnection.objects.filter(user=bob).exists()


@pytest.mark.usefixtures("single_user")
def test_the_servers_login_serves_a_user_without_their_own(alice, fake, env_file):
    env_file("owner@example.com", ENV_PASSWORD)
    client = client_of(alice)

    response = page(client)
    wait_open("owner@example.com")

    assert (response.json()["login"], response.json()["own"]) == ("owner@example.com", False)
    assert ENV_PASSWORD not in text(response)
    assert fake.login_calls == [("owner@example.com", ENV_PASSWORD, None)]
    connection = AnkiWebConnection.objects.get(user=alice)
    assert connection.source == AnkiWebConnection.ENVIRONMENT
    assert ENV_PASSWORD not in repr(list(AnkiWebConnection.objects.values_list()))


@pytest.mark.usefixtures("single_user")
def test_the_real_environment_comes_before_the_env_file(alice, fake, env_file, monkeypatch):
    env_file("file@example.com", "file-password")
    monkeypatch.setenv(accounts.USER_ENV, "real@example.com")
    monkeypatch.setenv(accounts.PASSWORD_ENV, ENV_PASSWORD)

    assert accounts.environment_credentials().username == "real@example.com"
    assert accounts.environment_credentials().password == ENV_PASSWORD


@pytest.mark.usefixtures("single_user")
@pytest.mark.parametrize(("user", "password"), [("owner@example.com", " "), ("", "pw")])
def test_a_blank_server_login_counts_as_unset(alice, fake, env_file, user, password):
    env_file(user, password)

    response = page(client_of(alice))

    assert response.json()["login"] is None
    assert fake.login_calls == []


def test_multi_user_mode_never_uses_the_servers_login(alice, fake, env_file):
    env_file("owner@example.com", ENV_PASSWORD)

    response = page(client_of(alice))

    assert response.json()["login"] is None
    assert fake.login_calls == []


def test_a_server_login_row_from_single_user_mode_is_ignored_in_multi_user_mode(
    alice,
    fake,
    env_file,
    single_user,  # noqa: ARG001
    monkeypatch,
):
    env_file("owner@example.com", ENV_PASSWORD)
    client = client_of(alice)
    page(client)
    wait_open("owner@example.com")
    loop.run(registry.release_store("owner@example.com"))
    from lexiflux.lexiflux_settings import settings as lexiflux_settings  # noqa: PLC0415

    monkeypatch.setattr(lexiflux_settings.lexiflux, "skip_auth", False)

    response = page(client)

    assert response.json()["login"] is None
    assert accounts.DjangoPersistence("owner@example.com").credentials() is None
    assert accounts.DjangoPersistence("owner@example.com").load_auth() is None


@pytest.mark.usefixtures("single_user")
def test_the_readers_own_login_wins_over_the_servers(alice, fake, env_file):
    env_file("owner@example.com", ENV_PASSWORD)
    client = client_of(alice)
    page(client)
    wait_open("owner@example.com")

    connect(client, "alice@example.com")
    wait_open("alice@example.com")
    response = page(client)

    assert (response.json()["login"], response.json()["own"]) == ("alice@example.com", True)
    assert registry.state("owner@example.com")[0] is None


@pytest.mark.usefixtures("single_user")
def test_the_same_username_from_the_server_or_the_reader_uses_one_folder(alice, fake, env_file):
    env_file("Owner@Example.com", ENV_PASSWORD)
    client = client_of(alice)
    page(client)
    wait_open("owner@example.com")
    account = AnkiWebAccount.objects.get()

    connect(client, "owner@example.com")
    store = wait_open("owner@example.com")

    assert AnkiWebAccount.objects.get() == account
    assert store.folder == accounts.folder_of("Owner@Example.com")
    assert AnkiWebConnection.objects.get().source == AnkiWebConnection.OWN


def test_the_developers_real_env_file_is_never_read():
    assert accounts.anki_env_file() != broker.env_file()
    assert not accounts.anki_env_file().exists()


def add_note(store, front: str) -> None:
    async def write():
        async with store._lock:
            collection = store.collection
            note = collection.new_note(collection.models.by_name("Basic"))
            note["Front"] = front
            collection.add_note(note, collection.decks.id_for_name("Default"))

    loop.run(write(), timeout=30)


def note_count(store) -> int:
    async def count():
        async with store._lock:
            return store.collection.note_count()

    return loop.run(count(), timeout=30)


def test_switching_accounts_keeps_each_collection_to_itself(alice, fake):
    client = client_of(alice)
    connect(client, "first@example.com")
    first = wait_open("first@example.com")
    add_note(first, "only in the first")

    connect(client, "second@example.com")
    second = wait_open("second@example.com")
    assert first.collection is None
    assert note_count(second) == 0
    assert second.folder != first.folder

    connect(client, "first@example.com")
    again = wait_open("first@example.com")
    assert again.folder == first.folder
    assert note_count(again) == 1
    assert fake.full_downloads == []


def test_a_followed_endpoint_is_stored_and_changes_nothing_else(alice, fake):
    client = client_of(alice)
    connect(client, "alice@example.com")
    store = wait_open("alice@example.com")

    connection = AnkiWebConnection.objects.get()
    assert key_store.decrypt(connection.encrypted_endpoint, accounts.ANKIWEB_SALT) == (
        "https://shard/"
    )
    assert connection.account.username == "alice@example.com"
    assert store.folder == accounts.folder_of("alice@example.com")


def test_opening_the_page_never_runs_the_bootstrap_in_the_request(alice, fake, env_file):
    connect(client_of(alice), "alice@example.com")
    loop.run(registry.release_store("alice@example.com"))
    entered, release = threading.Event(), threading.Event()
    original = fake.sync_collection

    def blocked(collection, auth):
        entered.set()
        release.wait(30)
        return original(collection, auth)

    fake.sync_collection = blocked
    try:
        response = page(client_of(alice))
        assert response.json()["sync"]["state"] == "preparing"
        assert entered.wait(10)
    finally:
        release.set()
    wait_open("alice@example.com")


def test_the_page_shows_the_last_known_state_when_status_is_slow(alice, fake, monkeypatch):
    client = client_of(alice)
    connect(client, "alice@example.com")
    wait_open("alice@example.com")
    first = page(client)
    assert first.json()["sync"]["last"]["result"] is not None

    release = threading.Event()
    original = fake.sync_status

    def slow(collection, auth):
        release.wait(30)
        return original(collection, auth)

    fake.sync_status = slow
    monkeypatch.setattr(accounts, "STATUS_TIMEOUT_SECONDS", 0.2)
    try:
        started = time.monotonic()
        response = page(client)
        assert time.monotonic() - started < 5
        assert response.json()["sync"]["last"] == first.json()["sync"]["last"]
    finally:
        release.set()


def test_a_rejected_key_of_the_readers_own_login_asks_to_log_in_again(alice, fake):
    fake.required.append(SyncError("expired", None, None, None, SyncErrorKind.AUTH))
    client = client_of(alice)
    connect(client, "alice@example.com")
    with pytest.raises(Exception, match="log in again"):
        wait_open("alice@example.com")

    response = page(client)

    assert "AnkiWeb needs you to log in again" in text(response)
    assert len(fake.login_calls) == 1


def test_a_one_way_sync_state_offers_to_take_ankiwebs_copy(alice, fake):
    client = client_of(alice)
    connect(client, "alice@example.com")
    store = wait_open("alice@example.com")
    media = Path(store.collection.media.dir()) / "kept.wav"
    media.write_bytes(b"audio")
    fake.status_required = SyncCollectionResponse.FULL_SYNC

    response = page(client)
    assert response.json()["sync"]["last"]["one_way"] is True

    fake.required.append(SyncCollectionResponse.FULL_SYNC)
    download = fake.full_download

    def downloaded(*args, **kwargs):
        fake.status_required = SyncCollectionResponse.NO_CHANGES
        return download(*args, **kwargs)

    fake.full_download = downloaded
    taken = send(client, "anki_take_copy").json()["sync"]
    assert (taken["state"], taken["last"]["one_way"]) == ("open", False)
    fresh = wait_open("alice@example.com")

    assert fresh is not store
    assert fake.full_downloads == [("https://shard/", 42)]
    assert media.read_bytes() == b"audio"
    # Sent again after a lost answer: AnkiWeb's copy is not taken twice.
    work = send(client, "anki_take_copy").json()["work"]
    assert work["state"] == "failed"
    assert "Nothing was taken" in work["error"]
    assert wait_open("alice@example.com") is fresh


def test_a_copy_is_taken_only_by_a_fresh_state(alice, fake, monkeypatch):
    client = client_of(alice)
    connect(client, "alice@example.com")
    store = wait_open("alice@example.com")
    fake.status_required = SyncCollectionResponse.FULL_SYNC
    assert page(client).json()["sync"]["last"]["one_way"] is True
    fake.status_required = SyncCollectionResponse.NO_CHANGES
    original = fake.sync_status

    def slow(collection, auth):
        time.sleep(0.5)
        return original(collection, auth)

    fake.sync_status = slow
    monkeypatch.setattr(accounts, "STATUS_TIMEOUT_SECONDS", 0.05)
    assert send(client, "anki_take_copy").json()["work"]["state"] == "failed"
    assert wait_open("alice@example.com") is store
    assert fake.full_downloads == []


def test_no_copy_without_an_account(alice, fake):
    work = send(client_of(alice), "anki_take_copy").json()["work"]
    assert (work["state"], work["error"]) == (
        "failed",
        "Nothing was taken: AnkiWeb is not connected.",
    )


def test_a_failed_copy_is_told(alice, fake):
    client = client_of(alice)
    connect(client, "alice@example.com")
    wait_open("alice@example.com")
    fake.status_required = SyncCollectionResponse.FULL_SYNC
    fake.required.append(SyncCollectionResponse.FULL_SYNC)

    def broken(*_args, **_kwargs):
        raise RuntimeError("AnkiWeb is down")

    fake.full_download = broken
    work = send(client, "anki_take_copy").json()["work"]

    assert work["state"] == "failed"
    assert "AnkiWeb is down" in work["error"]


class TestSlowAnkiWeb:
    """No request waits for AnkiWeb, so no time limit of a server or a browser can end its work."""

    @pytest.fixture(autouse=True)
    def in_background(self, jobs_in_the_request, monkeypatch):
        monkeypatch.setattr(anki_views.JOBS, "in_background", True)

    @pytest.fixture
    def gate(self, fake):
        entered, release = threading.Event(), threading.Event()
        log_in = fake.login

        def slow(*args):
            entered.set()
            assert release.wait(30)
            return log_in(*args)

        fake.login = slow
        yield entered, release
        release.set()
        self.finish()
        wait_open("alice@example.com")

    @staticmethod
    def finish() -> None:
        for thread in threading.enumerate():
            if thread.name.startswith("lexiflux-connect"):
                thread.join(30)

    def test_every_request_is_answered_at_once(self, db_init, alice, fake, gate):
        entered, release = gate
        client = client_of(alice)
        started = time.monotonic()

        answer = connect(client, "alice@example.com", job_id="one").json()
        assert entered.wait(10)
        assert answer["work"]["state"] == "working"
        assert (answer["login"], answer["sync"]) == (None, None)
        assert page(client).json()["work"]["state"] == "working"
        for name in ("api_settings", "api_ai_keys", "api_words_export", "api_library"):
            assert client.get(reverse(name)).status_code == 200
        assert time.monotonic() - started < 10

        release.set()
        self.finish()
        wait_open("alice@example.com")
        answer = page(client).json()
        assert answer["login"] == "alice@example.com"
        assert (answer["work"]["id"], answer["work"]["state"]) == ("one", "done")
        assert PASSWORD not in repr(anki_views.JOBS.last(alice.pk))

    def test_asked_twice_it_runs_once(self, alice, fake, gate):
        _, release = gate
        client = client_of(alice)
        connect(client, "alice@example.com", job_id="one")
        connect(client, "alice@example.com", job_id="one")
        assert connect(client, "other@example.com", job_id="two").json()["work"]["id"] == "one"
        release.set()
        self.finish()
        wait_open("alice@example.com")
        connect(client, "alice@example.com", job_id="one")
        self.finish()

        assert len(fake.login_calls) == 1
        assert page(client).json()["login"] == "alice@example.com"

    def test_a_job_of_one_reader_is_unknown_to_another(self, alice, bob, fake, gate):
        connect(client_of(alice), "alice@example.com")
        assert page(client_of(bob)).json()["work"] is None

    def test_a_job_needs_a_name(self, alice):
        response = client_of(alice).post(
            reverse("anki_disconnect"), {}, content_type="application/json"
        )
        assert response.status_code == 400
