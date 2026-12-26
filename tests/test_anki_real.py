import os
import uuid

import allure
import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from lexiflux.anki import accounts, loop, registry
from lexiflux.language.google_languages import populate_languages

pytestmark = [
    pytest.mark.real_anki,
    pytest.mark.skipif(
        os.environ.get("LEXIFLUX_REAL_ANKI") != "1",
        reason="syncs with the real AnkiWeb; set LEXIFLUX_REAL_ANKI=1",
    ),
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("single_user"),
    allure.epic("Instant Anki"),
    allure.feature("Real AnkiWeb"),
]


def test_the_servers_login_bootstraps_a_scratch_collection_and_shows_the_sync():
    """Writes no cards, so nothing is uploaded: the collection lands in the test's temp folder."""
    credentials = accounts.environment_credentials()
    assert credentials is not None, "set LEXIFLUX_ANKIWEB_USER and _PASSWORD"
    user = get_user_model().objects.create_user(username="reader", password="x", is_approved=True)
    client = Client()
    client.force_login(user)
    account = credentials.username.lower()

    first = client.get(reverse("api_anki")).json()
    store = loop.run(registry.store_for(account, accounts.make_store(account)), timeout=900)
    loop.run(store.sync_now(), timeout=900)
    response = client.get(reverse("api_anki"))
    sync = response.json()["sync"]

    assert (first["login"], first["own"]) == (credentials.username, False)
    assert store.collection is not None
    assert store.sync_error is None
    assert sync["last"]["result"] == "ok"
    assert credentials.password not in response.content.decode()
    error = loop.run(registry.release_store(account), timeout=900)
    assert error is None


def _fresh_store(account: str, home):
    registry.ANKI_HOME = home
    store = loop.run(registry.store_for(account, accounts.make_store(account)), timeout=900)
    loop.run(store.sync_now(), timeout=900)
    assert store.sync_error is None
    return store


def _deck_notes(store, deck: str) -> list:
    collection = store.collection
    assert collection is not None
    return [collection.get_note(note_id) for note_id in collection.find_notes(f'"deck:{deck}"')]


def test_a_looked_up_word_reaches_ankiweb_and_its_throwaway_deck_is_removed_again(
    tmp_path,
    monkeypatch,
):
    """Adds one Japanese word (no audio) to a uniquely named deck, reads it back from AnkiWeb
    in an empty folder, then deletes that note and that deck, and checks AnkiWeb lost them."""
    from lexiflux.anki import instant  # noqa: PLC0415
    from lexiflux.models import Language, LanguagePreferences, TranslationHistory  # noqa: PLC0415

    monkeypatch.setattr(registry, "ANKI_HOME", registry.ANKI_HOME)
    credentials = accounts.environment_credentials()
    assert credentials is not None, "set LEXIFLUX_ANKIWEB_USER and _PASSWORD"
    account = credentials.username.lower()
    token = uuid.uuid4().hex[:8]
    deck = f"Lexiflux smoke {token}"
    term = f"試験{token}"
    user = get_user_model().objects.create_user(username="reader", password="x", is_approved=True)
    client = Client()
    client.force_login(user)
    assert client.get(reverse("api_anki")).json()["own"] is False
    populate_languages()
    japanese = Language.objects.get(google_code="ja")
    preferences = LanguagePreferences.get_or_create_language_preferences(user, japanese)
    preferences.anki_deck = deck
    preferences.save()
    history = TranslationHistory(
        user=user,
        source_language=japanese,
        target_language=Language.objects.get(google_code="ru"),
        term=term,
        translation="проверка",
    )

    writer = _fresh_store(account, tmp_path / "writer")
    due = instant.remember(history, preferences, user)
    assert due is not None
    instant.write(*due)
    assert instant.write_errors.get(account) is None
    assert term in [note.fields[0] for note in _deck_notes(writer, deck)]
    assert loop.run(registry.release_store(account), timeout=900) is None

    reader = _fresh_store(account, tmp_path / "reader")
    written = _deck_notes(reader, deck)
    try:
        assert len(written) == 3
        assert any(term in "".join(note.fields) for note in written)
        assert "[sound:" not in "".join("".join(note.fields) for note in written)
    finally:
        collection = reader.collection
        assert collection is not None
        collection.remove_notes([note.id for note in written])
        deck_id = collection.decks.id_for_name(deck)
        if deck_id:
            collection.decks.remove([deck_id])
        loop.run(reader.sync_now(), timeout=900)
        assert reader.sync_error is None
        assert loop.run(registry.release_store(account), timeout=900) is None

    checker = _fresh_store(account, tmp_path / "checker")
    assert _deck_notes(checker, deck) == []
    assert checker.collection is not None
    assert checker.collection.decks.id_for_name(deck) is None
    assert loop.run(registry.release_store(account), timeout=900) is None
