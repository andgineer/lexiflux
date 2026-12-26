import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import allure
import pytest
from anki.sync_pb2 import SyncCollectionResponse
from django.urls import reverse

from lexiflux.anki import accounts, instant, loop, registry
from lexiflux.anki.store import NOTE_TYPE_NAME, WordKey
from lexiflux.language import key_store
from lexiflux.language.translation import GoogleTranslator
from lexiflux.models import (
    AnkiWebAccount,
    AnkiWebConnection,
    AnkiWord,
    Book,
    BookPage,
    Language,
    LanguagePreferences,
    TranslationHistory,
)
from lexiflux.speech import worker
from lexiflux.speech.speech_routing import SpeechRouter
from lexiflux.views import lexical_views
from tests.anki_fakes import FakeSyncBackend
from tests.speech_fakes import FakeVoice

pytestmark = [
    pytest.mark.django_db(transaction=True),
    allure.epic("Instant Anki"),
    allure.feature("Cards on lookup"),
]

ACCOUNT = "reader@example.com"
SOFA = "The old sofa had broken springs."
HAND = "Die Hand ist kalt."


@pytest.fixture
def fake(monkeypatch) -> FakeSyncBackend:
    backend = FakeSyncBackend([])
    monkeypatch.setattr(accounts, "sync_backend", lambda: backend)
    return backend


def connect(user, account: str = ACCOUNT) -> None:
    anki_account, _ = AnkiWebAccount.objects.get_or_create(username=account)
    AnkiWebConnection.objects.update_or_create(
        user=user,
        defaults={
            "account": anki_account,
            "username": account,
            "encrypted_key": key_store.encrypt("persisted-key", accounts.ANKIWEB_SALT),
            "encrypted_endpoint": key_store.encrypt("https://shard/", accounts.ANKIWEB_SALT),
            "source": AnkiWebConnection.OWN,
        },
    )


@pytest.fixture
def connected(user, fake):
    connect(user)
    return user


class FakePool:
    def __init__(self, *answers):
        self.answers = list(answers)

    def ask(self, prompt, **kwargs):  # noqa: ARG002
        return SimpleNamespace(text=self.answers.pop(0))


def lookup(client, user, book, text, translation="весна", word_id="5", pool_answer=None):
    page = book.pages.get(number=1)
    page.content, page.word_slices, page.word_to_sentence_map = text, None, None
    page.save()
    client.force_login(user)
    preferences = LanguagePreferences.get_or_create_language_preferences(
        user=user,
        language=book.language,
    )
    preferences.user_language = Language.objects.get(name="Russian")
    preferences.inline_translation_type = "Dictionary"
    preferences.inline_translation_parameters = {"dictionary": "Google"}
    preferences.save()
    pool = FakePool(pool_answer) if pool_answer else FakePool("")
    with (
        patch.object(GoogleTranslator, "translate", return_value=translation),
        patch("lexiflux.language.llm.llms_for", side_effect=lambda _user: pool),
    ):
        response = client.get(
            reverse("translate"),
            {
                "lexical-article": "0",
                "book-code": book.code,
                "book-page-number": "1",
                "word-ids": word_id,
            },
        )
    assert response.status_code == 200
    return response


def store():
    return loop.run(registry.store_for(ACCOUNT, accounts.make_store(ACCOUNT)), timeout=30)


def notes(account: str = ACCOUNT) -> list[tuple[str, str, str]]:
    the_store = loop.run(registry.store_for(account, accounts.make_store(account)), timeout=30)

    async def read():
        async with the_store._lock:
            collection = the_store.collection
            result = []
            for note_id in collection.find_notes(""):
                note = collection.get_note(note_id)
                deck = collection.decks.name(note.cards()[0].did)
                result.append((note["Front"], note["Back"], deck))
            return sorted(result)

    return loop.run(read(), timeout=30)


def word(term: str, language: str = "en") -> AnkiWord:
    return AnkiWord.objects.get(term=term, language_id=language)


def test_a_lookup_adds_three_notes_to_the_languages_deck(client, connected, book, fake):
    lookup(client, connected, book, SOFA)

    row = word("springs")
    assert len(row.note_ids) == 3
    assert notes() == sorted(
        [
            ("springs", "весна<br><br>The old sofa had broken springs", "Lexiflux - English"),
            (
                "The old sofa had broken __(весна)___",
                "springs (весна)<br><br>The old sofa had broken springs",
                "Lexiflux - English",
            ),
            ("весна", "springs<br><br>The old sofa had broken springs", "Lexiflux - English"),
        ],
    )
    model = store().collection.models.by_name(NOTE_TYPE_NAME)
    assert model is not None


def test_a_repeat_lookup_and_a_pool_translation_update_the_notes_in_place(
    client,
    connected,
    book,
    fake,
):
    lookup(client, connected, book, SOFA)
    first_ids = word("springs").note_ids

    lookup(client, connected, book, SOFA, translation="родник")
    assert word("springs").note_ids == first_ids
    assert any(front == "родник" for front, _, _ in notes())
    assert len(notes()) == 3

    lookup(client, connected, book, SOFA, translation="родник", pool_answer="пружина")
    assert word("springs").note_ids == first_ids
    assert any(front == "пружина" for front, _, _ in notes())
    assert len(notes()) == 3


def test_a_deleted_book_and_a_new_lookup_keep_the_same_notes(client, connected, book, fake, author):
    lookup(client, connected, book, SOFA)
    first_ids = word("springs").note_ids
    other = Book.objects.create(
        title="Other",
        author=author,
        language=book.language,
        code="other-book",
        owner=connected,
    )
    BookPage.objects.create(book=other, number=1, content="x")
    book.delete()

    lookup(client, connected, other, SOFA)

    assert word("springs").note_ids == first_ids
    assert len(notes()) == 3


def test_a_note_the_reader_deleted_is_not_re_added(client, connected, book, fake):
    lookup(client, connected, book, SOFA)
    the_store = store()
    first = word("springs").note_ids[0]

    async def delete():
        async with the_store._lock:
            the_store.collection.remove_notes([first])

    loop.run(delete(), timeout=30)

    lookup(client, connected, book, SOFA, translation="родник")

    assert len(notes()) == 2
    assert word("springs").note_ids[0] == first


def test_a_renamed_deck_takes_new_words_and_leaves_old_notes(client, connected, book, fake):
    lookup(client, connected, book, SOFA)
    preferences = LanguagePreferences.objects.get(user=connected, language=book.language)
    preferences.anki_deck = "My English"
    preferences.save()

    lookup(client, connected, book, SOFA, word_id="4")

    decks = {(front, deck) for front, _, deck in notes()}
    assert ("springs", "Lexiflux - English") in decks
    assert ("broken", "My English") in decks
    lookup(client, connected, book, SOFA, translation="родник")
    assert ("springs", "Lexiflux - English") in {(f, d) for f, _, d in notes()}


def test_a_switched_off_language_adds_nothing(client, connected, book, fake):
    preferences = LanguagePreferences.get_or_create_language_preferences(
        user=connected,
        language=book.language,
    )
    preferences.anki_instant = False
    preferences.save()

    lookup(client, connected, book, SOFA)

    assert not AnkiWord.objects.exists()
    assert registry.state(ACCOUNT)[0] is None


def test_a_reader_without_ankiweb_adds_nothing(client, user, book, fake):
    lookup(client, user, book, SOFA)

    assert not AnkiWord.objects.exists()
    assert fake.calls == []


def test_a_history_translation_matching_no_row_adds_nothing(connected, fake):
    instant.after_history_translation(123456)

    assert not AnkiWord.objects.exists()


def test_a_context_without_marks_gets_the_plain_sentence_on_the_blank_note():
    history = TranslationHistory(term="Hand", translation="рука", context="Die Hand ist kalt.")

    fields = instant.card_fields(history)

    assert fields[1] == ("Die Hand ist kalt.", "Hand (рука)<br><br>Die Hand ist kalt.")


def test_the_same_deck_for_two_languages_keeps_their_words_apart(client, connected, book, fake):
    german = Language.objects.get(name="German")
    for language in (book.language, german):
        preferences = LanguagePreferences.get_or_create_language_preferences(
            user=connected,
            language=language,
        )
        preferences.anki_deck = "Shared"
        preferences.save()
    book.language = german
    book.save()
    lookup(client, connected, book, HAND, word_id="1")
    german_row = word("Hand", "de")
    german_notes = notes()
    book.language = Language.objects.get(name="English")
    book.save()

    lookup(client, connected, book, "My Hand is cold.", word_id="1", translation="ладонь")

    assert len(notes()) == 6
    assert word("Hand", "de").note_ids == german_row.note_ids
    assert set(german_notes) <= set(notes())


def test_a_word_waiting_on_a_broken_note_type_goes_to_the_current_deck_once_fixed(
    client,
    connected,
    book,
    fake,
):
    the_store = store()

    async def break_note_type():
        async with the_store._lock:
            models = the_store.collection.models
            model = models.new(NOTE_TYPE_NAME)
            for name in ("Front", "Wrong"):
                models.add_field(model, models.new_field(name))
            template = models.new_template("Card 1")
            template["qfmt"] = "{{Front}}"
            models.add_template(model, template)
            models.add(model)

    async def fix_note_type():
        async with the_store._lock:
            models = the_store.collection.models
            models.remove(models.by_name(NOTE_TYPE_NAME)["id"])

    loop.run(break_note_type(), timeout=30)
    lookup(client, connected, book, SOFA)
    assert word("springs").note_ids is None
    assert "fix or delete it in Anki" in instant.write_errors[ACCOUNT]

    preferences = LanguagePreferences.objects.get(user=connected, language=book.language)
    preferences.anki_deck = "Fixed deck"
    preferences.save()
    loop.run(fix_note_type(), timeout=30)
    lookup(client, connected, book, SOFA)

    assert {deck for _, _, deck in notes()} == {"Fixed deck"}
    assert ACCOUNT not in instant.write_errors


def test_an_update_behind_a_broken_note_type_is_written_after_a_sync(
    client,
    connected,
    book,
    fake,
):
    lookup(client, connected, book, SOFA)
    the_store = store()
    saved = {}

    async def break_note_type():
        async with the_store._lock:
            models = the_store.collection.models
            model = models.by_name(NOTE_TYPE_NAME)
            saved["model"] = model
            models.rename_field(model, model["flds"][1], "Wrong")
            models.update_dict(model)

    async def fix_note_type():
        async with the_store._lock:
            models = the_store.collection.models
            model = models.by_name(NOTE_TYPE_NAME)
            models.rename_field(model, model["flds"][1], "Back")
            models.update_dict(model)

    loop.run(break_note_type(), timeout=30)
    lookup(client, connected, book, SOFA, translation="родник")
    assert word("springs").notes_behind is True

    loop.run(fix_note_type(), timeout=30)
    loop.run(the_store.sync_now(), timeout=30)
    loop.run(the_store.write_pending(), timeout=30)

    assert word("springs").notes_behind is False
    assert any(front == "родник" for front, _, _ in notes())


def test_a_sync_starting_while_a_word_is_pending_does_not_mark_it(connected):
    account = AnkiWebAccount.objects.get(username=ACCOUNT)
    AnkiWord.objects.create(
        account=account,
        language_id="en",
        term="pending",
        fields=[["a", "b"], ["c", "d"], ["e", "f"]],
        deck="Deck",
    )
    persistence = accounts.DjangoPersistence(ACCOUNT)

    persistence.mark_synced(1e12)

    assert word("pending").reached_ankiweb is False


def test_a_row_written_after_a_sync_started_is_not_marked(connected):
    account = AnkiWebAccount.objects.get(username=ACCOUNT)
    AnkiWord.objects.create(
        account=account,
        language_id="en",
        term="late",
        fields=[["a", "b"], ["c", "d"], ["e", "f"]],
        deck="Deck",
        note_ids=[1, 2, 3],
        changed_since=True,
        notes_written_at=200.0,
    )

    accounts.DjangoPersistence(ACCOUNT).mark_synced(100.0)
    assert word("late").reached_ankiweb is False
    accounts.DjangoPersistence(ACCOUNT).mark_synced(300.0)
    assert (word("late").reached_ankiweb, word("late").changed_since) == (True, False)


def test_a_store_write_of_older_fields_keeps_the_row_behind(connected):
    account = AnkiWebAccount.objects.get(username=ACCOUNT)
    AnkiWord.objects.create(
        account=account,
        language_id="en",
        term="race",
        fields=[["new", "b"], ["c", "d"], ["e", "f"]],
        deck="Deck",
        note_ids=[1, 2, 3],
        notes_behind=True,
    )
    persistence = accounts.DjangoPersistence(ACCOUNT)
    older = replace(
        persistence.row(WordKey("en", "race")),
        fields=(("old", "b"), ("c", "d"), ("e", "f")),
        notes_behind=False,
    )

    persistence.save_row(older)

    assert word("race").notes_behind is True
    assert word("race").fields[0] == ["new", "b"]


def test_a_history_save_racing_the_write_leaves_the_state_row_intact(
    client,
    connected,
    book,
    fake,
):
    lookup(client, connected, book, SOFA)
    row = word("springs")
    history = TranslationHistory.objects.get(term="springs")
    history.translation = "changed elsewhere"
    history.save()

    assert word("springs").note_ids == row.note_ids
    assert word("springs").fields == row.fields


def test_a_disconnected_account_is_never_opened_by_a_waiting_write(connected, fake):
    AnkiWebConnection.objects.all().delete()

    instant.write(ACCOUNT, WordKey("en", "springs"))

    assert registry.state(ACCOUNT) == (None, False, None)
    assert not accounts.folder_of(ACCOUNT).exists()
    assert fake.calls == []


def test_a_fresh_bootstrap_re_adds_only_words_ankiweb_never_had(client, connected, book, fake):
    lookup(client, connected, book, SOFA)
    loop.run(store().sync_now(), timeout=30)
    lookup(client, connected, book, SOFA, word_id="4")
    fake.required.append(SyncCollectionResponse.FULL_SYNC)

    fresh = loop.run(registry.take_ankiweb_copy(ACCOUNT, accounts.make_store(ACCOUNT)), timeout=30)

    async def fronts():
        async with fresh._lock:
            collection = fresh.collection
            return sorted(collection.get_note(n)["Front"] for n in collection.find_notes(""))

    assert "broken" in loop.run(fronts(), timeout=30)
    assert "springs" not in loop.run(fronts(), timeout=30)


def test_the_popup_never_waits_for_the_write(client, connected, book, fake):
    held = []
    with patch.object(lexical_views, "in_background", side_effect=held.append):
        lookup(client, connected, book, SOFA)

    assert word("springs").note_ids is None
    assert registry.state(ACCOUNT)[0] is None
    for work in held:
        work()
    assert len(word("springs").note_ids) == 3


@pytest.fixture
def voice(monkeypatch) -> FakeVoice:
    piper = FakeVoice("Piper", [], speak_gate=threading.Event())
    monkeypatch.setattr(worker, "router_factory", lambda: SpeechRouter(piper, None))
    return piper


def drain() -> None:
    assert worker.WORKER.drain(30), "the speech worker did not finish"


def test_lookup_queues_the_recording_before_the_cards(client, connected, book, fake, voice):
    held = []
    with patch.object(lexical_views, "in_background", side_effect=held.append):
        lookup(client, connected, book, SOFA)

    assert (ACCOUNT, "en", "springs") in worker.WORKER._keys
    assert registry.state(ACCOUNT)[0] is None
    voice.speak_gate.set()
    drain()
    for work in held:
        work()
    drain()

    front = next(front for front, _, _ in notes() if front.startswith("springs"))
    assert front.endswith(f"[sound:{word('springs').recording}]")
    assert [call for call in voice.calls if call[0] == "Piper"] == [("Piper", "springs")]


def test_lookup_of_a_recorded_word_queues_nothing(client, connected, book, fake, voice):
    AnkiWord.objects.create(
        account=AnkiWebAccount.objects.get(username=ACCOUNT),
        language_id="en",
        term="springs",
        fields=[["a", "b"], ["c", "d"], ["e", "f"]],
        deck="Lexiflux - English",
        recording="springs.wav",
    )
    with patch.object(lexical_views, "in_background"):
        lookup(client, connected, book, SOFA)

    assert worker.WORKER._keys == set()


def test_lookup_with_anki_off_queues_nothing(client, connected, book, fake, voice):
    preferences = LanguagePreferences.get_or_create_language_preferences(
        user=connected,
        language=book.language,
    )
    preferences.anki_instant = False
    preferences.save()
    with patch.object(lexical_views, "in_background"):
        lookup(client, connected, book, SOFA)

    assert worker.WORKER._keys == set()
    assert voice.calls == []


def change_language(client, **changes):
    url = reverse("api_language_settings", args=["en"])
    return client.put(url, changes, content_type="application/json")


def test_the_anki_page_switches_a_language_off_and_renames_its_deck(client, connected, book):
    LanguagePreferences.get_or_create_language_preferences(user=connected, language=book.language)
    client.force_login(connected)
    (shown,) = [
        item for item in client.get(reverse("api_anki")).json()["languages"] if item["code"] == "en"
    ]
    assert (shown["instant"], shown["deck"]) == (True, "Lexiflux - English")

    change_language(client, anki_instant=False, anki_deck="My words")

    preferences = LanguagePreferences.objects.get(user=connected, language=book.language)
    assert (preferences.anki_instant, preferences.anki_deck) == (False, "My words")
    change_language(client, anki_instant=True, anki_deck="Lexiflux - English")
    preferences.refresh_from_db()
    assert (preferences.anki_instant, preferences.anki_deck) == (True, "")


def test_another_users_language_settings_cannot_be_changed(client, connected, book):
    other = LanguagePreferences.get_or_create_language_preferences(
        user=connected, language=book.language
    )
    from django.contrib.auth import get_user_model  # noqa: PLC0415

    intruder = get_user_model().objects.create_user(
        username="intruder",
        email="intruder@example.com",
        password="x",
        is_approved=True,
    )
    client.force_login(intruder)

    change_language(client, anki_deck="Hijacked")

    other.refresh_from_db()
    assert other.anki_deck == "" and other.anki_instant is True


def test_the_anki_page_shows_why_a_card_could_not_be_written(client, connected, book, fake):
    instant.write_errors[ACCOUNT] = (
        "The Lexiflux Translation Model note type is incompatible; fix or delete it in Anki"
    )
    try:
        client.force_login(connected)
        sync = client.get(reverse("api_anki")).json()["sync"]
        assert "fix or delete it in Anki" in sync["write_error"]
    finally:
        instant.write_errors.clear()


def export_page_languages(client, user) -> list[str]:
    client.force_login(user)
    return client.get(reverse("api_words_export")).json()["instant_anki"]


def test_the_export_page_names_the_languages_instant_anki_covers(client, connected, book, fake):
    lookup(client, connected, book, SOFA)

    assert export_page_languages(client, connected) == ["English"]

    preferences = LanguagePreferences.objects.get(user=connected, language=book.language)
    preferences.anki_instant = False
    preferences.save()
    assert export_page_languages(client, connected) == []


def test_the_export_page_says_nothing_without_ankiweb(client, user, book):
    lookup(client, user, book, SOFA)

    assert export_page_languages(client, user) == []
