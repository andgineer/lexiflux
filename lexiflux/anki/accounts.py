"""AnkiWeb accounts of lexiflux users: credentials, the stored sync key, the account's store."""

import logging
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.db import connections, transaction
from llmbroker.standalone.secrets import parse_env_file

from lexiflux.anki import loop, registry
from lexiflux.anki.notes import WordKey, WordRow, nfc
from lexiflux.anki.store import AnkiStore, Credentials, Tier, account_id
from lexiflux.anki.sync import PylibSyncBackend, SyncBackend
from lexiflux.language import broker, key_store
from lexiflux.models import (
    AnkiWebAccount,
    AnkiWebConnection,
    AnkiWord,
    LanguageGroup,
    LanguagePreferences,
    TranslationHistory,
    WordsExport,
)
from lexiflux.speech import worker

logger = logging.getLogger(__name__)

ANKIWEB_SALT = "lexiflux.ankiweb"
USER_ENV = "LEXIFLUX_ANKIWEB_USER"
PASSWORD_ENV = "LEXIFLUX_ANKIWEB_PASSWORD"  # noqa: S105 - the variable's name, not a secret.
STATUS_TIMEOUT_SECONDS = 2.0


class ConnectError(RuntimeError):
    """The AnkiWeb login could not be made; the message is for the reader."""


def anki_env_file() -> Path:
    return broker.env_file()


def sync_backend() -> SyncBackend:
    return PylibSyncBackend()


def environment_credentials() -> Credentials | None:
    """The server's AnkiWeb login: the environment first, then .env; single-user mode only."""
    if not broker.serves_server_keys():
        return None
    values: dict[str, str] = {}
    try:
        values = parse_env_file(anki_env_file().read_text(encoding="utf-8"))
    except OSError:
        values = {}
    username = (os.environ.get(USER_ENV) or values.get(USER_ENV) or "").strip()
    password = (os.environ.get(PASSWORD_ENV) or values.get(PASSWORD_ENV) or "").strip()
    if not username or not password:
        return None
    return Credentials(username, password)


def _closing[T](call: Callable[..., T], *args: Any) -> T:
    try:
        return call(*args)
    finally:
        # Executor threads never finish a request, where Django closes connections.
        connections.close_all()


class DjangoPersistence:
    """The store's persistence interface on lexiflux's database, for one AnkiWeb account."""

    def __init__(self, username: str) -> None:
        self.username = username.strip().lower()

    def _connection(self) -> AnkiWebConnection | None:
        connection = (
            AnkiWebConnection.objects.select_related("account")
            .filter(account__username=self.username)
            .first()
        )
        if connection is None:
            return None
        if connection.source == AnkiWebConnection.ENVIRONMENT:
            environment = environment_credentials()
            if environment is None or environment.username.lower() != self.username:
                return None
        return connection

    def credentials(self) -> Credentials | None:
        return _closing(self._credentials)

    def _credentials(self) -> Credentials | None:
        connection = self._connection()
        if connection is None:
            return None
        if connection.source == AnkiWebConnection.ENVIRONMENT:
            return environment_credentials()
        return Credentials(connection.username, None)

    def load_auth(self) -> Any:
        return _closing(self._load_auth)

    def _load_auth(self) -> Any:
        from anki.sync import SyncAuth  # noqa: PLC0415

        connection = self._connection()
        if connection is None or not connection.encrypted_key:
            return None
        hkey = key_store.decrypt(connection.encrypted_key, ANKIWEB_SALT)
        if not hkey:
            return None
        endpoint = ""
        if connection.encrypted_endpoint:
            endpoint = key_store.decrypt(connection.encrypted_endpoint, ANKIWEB_SALT) or ""
        return SyncAuth(hkey=hkey, endpoint=endpoint)

    def save_auth(self, auth: Any) -> None:
        _closing(self._save_auth, auth)

    def _save_auth(self, auth: Any) -> None:
        AnkiWebConnection.objects.filter(account__username=self.username).update(
            encrypted_key=key_store.encrypt(auth.hkey, ANKIWEB_SALT),
            encrypted_endpoint=key_store.encrypt(auth.endpoint or "", ANKIWEB_SALT),
        )

    def drop_auth(self) -> None:
        _closing(
            lambda: AnkiWebConnection.objects.filter(account__username=self.username).update(
                encrypted_key="",
            ),
        )

    def empty_account(self) -> bool:
        return _closing(
            lambda: bool(
                AnkiWebAccount.objects.filter(username=self.username)
                .values_list("empty_account", flat=True)
                .first(),
            ),
        )

    def set_empty_account(self, value: bool) -> None:  # noqa: FBT001
        _closing(
            lambda: AnkiWebAccount.objects.filter(username=self.username).update(
                empty_account=value,
            ),
        )

    def _words(self) -> Any:
        return AnkiWord.objects.filter(account__username=self.username)

    def rows(self) -> list[WordRow]:
        return _closing(lambda: [_word_row(word) for word in self._words()])

    def row(self, key: WordKey) -> WordRow | None:
        return _closing(
            lambda: next(
                (
                    _word_row(word)
                    for word in self._words().filter(language_id=key.language, term=key.term)
                ),
                None,
            ),
        )

    def save_row(self, row: WordRow) -> None:
        _closing(self._save_row, row)

    def _save_row(self, row: WordRow) -> None:
        # The fields and the deck belong to the lookups; the store writes only what it did.
        with transaction.atomic():
            word = (
                self._words()
                .select_for_update()
                .filter(language_id=row.key.language, term=row.key.term)
                .first()
            )
            if word is None:
                account = AnkiWebAccount.objects.get(username=self.username)
                word = AnkiWord(
                    account=account,
                    language_id=row.key.language,
                    term=row.key.term,
                    fields=[list(pair) for pair in row.fields],
                    deck=row.deck,
                )
            newer_fields = word.pk is not None and _fields(word) != row.fields
            word.note_ids = list(row.note_ids) if row.note_ids is not None else None
            word.recording = row.recording
            word.reached_ankiweb = row.reached_ankiweb
            word.changed_since = row.changed_since
            # A lookup saved newer fields while these were written: they are still due.
            word.notes_behind = row.notes_behind or newer_fields
            word.notes_written_at = row.notes_written_at
            word.save()

    def takeover_tiers(self, row: WordRow) -> list[Tier]:
        return _closing(self._takeover_tiers, row)

    def _takeover_tiers(self, row: WordRow) -> list[Tier]:
        word = self._words().filter(language_id=row.key.language, term=row.key.term).first()
        own = Tier((row.deck,))
        if word is None or word.user_id is None:
            return [own]
        return takeover_tiers(word.user_id, row.key.language, row.key.term, row.deck)

    def mark_synced(self, started_at: float) -> None:
        _closing(
            lambda: self._words()
            .filter(note_ids__isnull=False, notes_written_at__lt=started_at)
            .update(reached_ankiweb=True, changed_since=False),
        )


def takeover_tiers(user_id: int, language: str, term: str, deck: str) -> list[Tier]:
    """Where the reader's earlier notes of a word may be: the language's Instant Anki deck, the
    decks its exports went to, then any deck except other languages'."""
    from lexiflux.anki import instant  # noqa: PLC0415 - instant imports this module.

    term = nfc(term)
    others_with_term = {
        other
        for other, other_term in TranslationHistory.objects.filter(user_id=user_id)
        .exclude(source_language_id=language)
        .values_list("source_language_id", "term")
        if nfc(other_term) == term
    }
    kin = {language} | set(
        LanguageGroup.objects.filter(languages=language).values_list("languages", flat=True),
    )
    deck_languages: dict[str, set[str]] = {}
    for export_language, name in (
        WordsExport.objects.filter(user_id=user_id)
        .exclude(deck_name="")
        .values_list("language_id", "deck_name")
    ):
        deck_languages.setdefault(name, set()).add(export_language)

    def shared_with_the_term(name: str) -> bool:
        # Another language exported here has this spelling too: its notes cannot be told apart.
        return bool((deck_languages.get(name, set()) - {language}) & others_with_term)

    tiers = []
    if not shared_with_the_term(deck):
        tiers.append(Tier((deck,)))
    exported = tuple(
        name
        for name, languages in deck_languages.items()
        if languages & kin and name != deck and not shared_with_the_term(name)
    )
    if exported:
        tiers.append(Tier(exported))
    if not others_with_term:
        others = {name for name, languages in deck_languages.items() if languages - {language}}
        others |= {
            instant.deck_of(preferences)
            for preferences in LanguagePreferences.objects.filter(user_id=user_id)
            .exclude(language_id=language)
            .select_related("language")
        }
        tiers.append(Tier(tuple(sorted(others)), include=False))
    return tiers


def _fields(word: AnkiWord) -> tuple[tuple[str, str], ...]:
    return tuple((front, back) for front, back in word.fields)


def _word_row(word: AnkiWord) -> WordRow:
    return WordRow(
        key=WordKey(word.language_id, word.term),
        fields=_fields(word),
        deck=word.deck,
        note_ids=tuple(word.note_ids) if word.note_ids is not None else None,
        recording=word.recording,
        reached_ankiweb=word.reached_ankiweb,
        changed_since=word.changed_since,
        notes_behind=word.notes_behind,
        notes_written_at=word.notes_written_at,
    )


def folder_of(username: str) -> Path:
    return registry.ANKI_HOME / account_id(username)


def make_store(username: str) -> Callable[[], AnkiStore]:
    def factory() -> AnkiStore:
        return AnkiStore(
            folder_of(username),
            DjangoPersistence(username),
            sync_backend=sync_backend(),
            recorder=worker.Recorder(username.strip().lower()),
        )

    return factory


@dataclass(frozen=True)
class Login:
    """Where a user's AnkiWeb login comes from, if they have one in this mode."""

    username: str
    source: str
    account: str


def login_of(user: Any) -> Login | None:
    """The user's AnkiWeb login: their own, else the server's in single-user mode."""
    connection = AnkiWebConnection.objects.select_related("account").filter(user=user).first()
    if connection is not None and connection.source == AnkiWebConnection.OWN:
        return Login(connection.username, connection.source, connection.account.username)
    environment = environment_credentials()
    if environment is None:
        return None
    if connection is not None and connection.account.username == environment.username.lower():
        return Login(
            environment.username,
            AnkiWebConnection.ENVIRONMENT,
            connection.account.username,
        )
    return _connect_environment(user, environment, connection)


def _connect_environment(
    user: Any,
    environment: Credentials,
    previous: AnkiWebConnection | None,
) -> Login | None:
    account_name = environment.username.lower()
    holder = AnkiWebConnection.objects.filter(account__username=account_name).first()
    if holder is not None and holder.user_id != user.id:
        return None
    if previous is not None:
        release(previous.account.username)
    with transaction.atomic():
        account, _ = AnkiWebAccount.objects.get_or_create(username=account_name)
        AnkiWebConnection.objects.update_or_create(
            user=user,
            defaults={
                "account": account,
                "username": environment.username,
                "encrypted_key": "",
                "encrypted_endpoint": "",
                "source": AnkiWebConnection.ENVIRONMENT,
            },
        )
    return Login(environment.username, AnkiWebConnection.ENVIRONMENT, account_name)


def connect(user: Any, username: str, password: str) -> str | None:
    """Log in, keep only the sync key; returns the error of the left account's last sync."""
    username = username.strip()
    account_name = username.lower()
    if not username or not password:
        raise ConnectError("Enter your AnkiWeb e-mail and password.")
    holder = AnkiWebConnection.objects.filter(account__username=account_name).first()
    if holder is not None and holder.user_id != user.id:
        raise ConnectError("This AnkiWeb account is connected to another lexiflux user.")
    auth = _login(username, password)
    previous = AnkiWebConnection.objects.select_related("account").filter(user=user).first()
    left_error = None
    if previous is not None and previous.account.username != account_name:
        left_error = release(previous.account.username)

    def save_login() -> None:
        with transaction.atomic():
            account, _ = AnkiWebAccount.objects.get_or_create(username=account_name)
            AnkiWebConnection.objects.update_or_create(
                user=user,
                defaults={
                    "account": account,
                    "username": username,
                    "encrypted_key": key_store.encrypt(auth.hkey, ANKIWEB_SALT),
                    "encrypted_endpoint": key_store.encrypt(auth.endpoint or "", ANKIWEB_SALT),
                    "source": AnkiWebConnection.OWN,
                },
            )

    # A store of this account still open would write its old key over the new one.
    loop.run(registry.release_store(account_name, lambda: _closing(save_login)))
    logger.info("Anki [%s] connected with the reader's own login", account_id(account_name))
    start_opening(account_name)
    return left_error


def _login(username: str, password: str) -> Any:
    from anki.collection import Collection  # noqa: PLC0415
    from anki.errors import SyncError, SyncErrorKind  # noqa: PLC0415

    # pylib logs in through an open collection; a throwaway one, so no account's is touched.
    registry.ANKI_HOME.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=registry.ANKI_HOME) as workspace:
        collection = Collection(str(Path(workspace) / "login.anki2"))
        try:
            return sync_backend().login(collection, username, password, None)
        except SyncError as exc:
            if exc.kind == SyncErrorKind.AUTH:
                raise ConnectError("AnkiWeb rejected this e-mail or password.") from exc
            raise ConnectError(f"Could not reach AnkiWeb: {exc}") from exc
        except OSError as exc:
            raise ConnectError(f"Could not reach AnkiWeb: {exc}") from exc
        finally:
            collection.close()


def disconnect(user: Any) -> str | None:
    """Sync once, close, forget the key; the folder and the words' state stay."""
    connection = AnkiWebConnection.objects.select_related("account").filter(user=user).first()
    if connection is None or connection.source != AnkiWebConnection.OWN:
        return None
    error = release(connection.account.username)
    connection.delete()
    logger.info("Anki [%s] disconnected", account_id(connection.account.username))
    return error


def release(account_name: str) -> str | None:
    try:
        return loop.run(registry.release_store(account_name))
    except Exception as exc:
        logger.exception("could not release the Anki collection of %s", account_name)
        return str(exc)


def start_opening(account_name: str) -> None:
    """Open the account's store in the background; a page never waits for a bootstrap."""
    store, opening, _error = registry.state(account_name)
    if store is not None or opening:
        return
    loop.submit(_open_quietly(account_name))


async def _open_quietly(account_name: str) -> None:
    try:
        await registry.store_for(account_name, make_store(account_name))
    except Exception as exc:  # noqa: BLE001 - the Anki page shows the error and retries.
        logger.warning("could not open the Anki collection of %s: %s", account_name, exc)


def take_ankiweb_copy(account_name: str) -> None:
    """Waits for the copy; whoever asks meanwhile learns that the collection is being prepared."""
    logger.info("Anki [%s] replacing lexiflux's copy with AnkiWeb's", account_id(account_name))
    loop.run(registry.take_ankiweb_copy(account_name, make_store(account_name)))
    # Of the collection that is gone.
    _last_status.pop(account_name, None)


_last_status: dict[str, Any] = {}


def needs_ankiweb_copy(account_name: str) -> bool:
    """Asks AnkiWeb, however long it takes; raises when the collection cannot be opened."""

    async def ask() -> bool:
        store = await registry.store_for(account_name, make_store(account_name))
        return (await store.status()).full_sync_required

    return loop.run(ask())


def status_of(account_name: str) -> tuple[str, Any, str | None]:
    """("open", status, None), ("preparing", last status, None) or ("error", last, message)."""
    store, opening, error = registry.state(account_name)
    if store is None:
        if error and not opening:
            start_opening(account_name)
            return "error", _last_status.get(account_name), error
        start_opening(account_name)
        return "preparing", _last_status.get(account_name), None
    try:
        state = loop.run(store.status(), timeout=STATUS_TIMEOUT_SECONDS)
    except TimeoutError:
        return "open", _last_status.get(account_name), None
    _last_status[account_name] = state
    return "open", state, None
