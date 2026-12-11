import unicodedata

import allure
import pytest
from anki.collection import ImportAnkiPackageOptions, ImportAnkiPackageRequest

from lexiflux.anki import accounts, instant, loop, registry
from lexiflux.anki.anki_common import create_anki_notes_data, get_anki_model_config
from lexiflux.anki.anki_file import export_words_to_anki_file
from lexiflux.anki.store import NOTE_TYPE_NAME
from lexiflux.models import (
    AnkiWord,
    Language,
    LanguagePreferences,
    TranslationHistory,
    WordsExport,
)
from tests.test_instant_anki import ACCOUNT, connect, fake  # noqa: F401 - fake is a fixture.

pytestmark = [
    pytest.mark.django_db(transaction=True),
    allure.epic("Instant Anki"),
    allure.feature("Words exported earlier"),
]

MARK = TranslationHistory.CONTEXT_MARK


@pytest.fixture
def reader(user, fake):  # noqa: F811
    connect(user)
    return user


def store():
    return loop.run(registry.store_for(ACCOUNT, accounts.make_store(ACCOUNT)), timeout=30)


def on_loop(work):
    the_store = store()

    async def run():
        async with the_store._lock:
            return work(the_store.collection)

    return loop.run(run(), timeout=30)


def remember(user, book, term, translation, language="en", sentence=None):
    sentence = sentence or f"Here {MARK}is {MARK}{term}{MARK} now."
    language = Language.objects.get(google_code=language)
    history, _ = TranslationHistory.objects.update_or_create(
        user=user,
        term=term,
        source_language=language,
        defaults={
            "translation": translation,
            "target_language": Language.objects.get(name="Russian"),
            "context": sentence,
            "book": book,
        },
    )
    return history


def look_up(user, book, term, translation, language="en"):
    history = remember(user, book, term, translation, language)
    preferences = LanguagePreferences.get_or_create_language_preferences(
        user=user,
        language=history.source_language,
    )
    instant.after_lookup(history, preferences, user, lambda work: work())
    return AnkiWord.objects.get(term=unicodedata.normalize("NFC", term), language_id=language)


def export_file(tmp_path, user, language, terms, deck):
    language = Language.objects.get(google_code=language)
    entries = TranslationHistory.objects.filter(user=user, source_language=language, term__in=terms)
    content, name = export_words_to_anki_file(language, entries, deck)
    path = tmp_path / name
    path.write_bytes(content.read())
    WordsExport.objects.create(
        user=user,
        language=language,
        word_count=len(terms),
        deck_name=deck,
        export_format="ankiFile",
    )
    options = ImportAnkiPackageOptions(with_scheduling=False)
    on_loop(
        lambda collection: collection.import_anki_package(
            ImportAnkiPackageRequest(package_path=str(path), options=options),
        ),
    )


def export_connect(user, language, terms, deck, shapes=(0, 1, 2)):
    language = Language.objects.get(google_code=language)
    entries = list(
        TranslationHistory.objects.filter(user=user, source_language=language, term__in=terms),
    )
    WordsExport.objects.create(
        user=user,
        language=language,
        word_count=len(terms),
        deck_name=deck,
        export_format="ankiConnect",
    )

    def add(collection):
        model = collection.models.by_name(NOTE_TYPE_NAME)
        if model is None:
            config = get_anki_model_config(NOTE_TYPE_NAME)
            model = collection.models.new(NOTE_TYPE_NAME)
            for name in config["inOrderFields"]:
                collection.models.add_field(model, collection.models.new_field(name))
            template = collection.models.new_template("Card 1")
            template["qfmt"] = "{{Front}}"
            template["afmt"] = "{{FrontSide}}<hr id='answer'>{{Back}}"
            collection.models.add_template(model, template)
            collection.models.add(model)
            model = collection.models.by_name(NOTE_TYPE_NAME)
        deck_id = collection.decks.id(deck)
        for entry in entries:
            for index, data in enumerate(create_anki_notes_data(entry, NOTE_TYPE_NAME, deck)):
                if index in shapes:
                    note = collection.new_note(model)
                    note["Front"] = data["fields"]["Front"]
                    note["Back"] = data["fields"]["Back"]
                    collection.add_note(note, deck_id)

    on_loop(add)


def all_notes():
    def read(collection):
        result = []
        for note_id in collection.find_notes(""):
            note = collection.get_note(note_id)
            deck = collection.decks.name(note.cards()[0].did)
            front, back = (note.fields + ["", ""])[:2]
            result.append((int(note_id), front, back, deck))
        return sorted(result)

    return on_loop(read)


def ids():
    return {note_id for note_id, *_ in all_notes()}


def test_words_from_two_files_and_ankiconnect_are_taken_over(tmp_path, reader, book):
    remember(reader, book, "Haus", "дом", "de")
    remember(reader, book, "Hund", "собака", "de")
    remember(reader, book, "Katze", "кошка", "de")
    export_file(tmp_path, reader, "de", ["Haus"], "German one")
    export_file(tmp_path, reader, "de", ["Hund"], "German two")
    export_connect(reader, "de", ["Katze"], "German three")
    before = ids()
    assert len(before) == 9

    for term, translation in (("Haus", "здание"), ("Hund", "пёс"), ("Katze", "кот")):
        row = look_up(reader, book, term, translation, "de")
        assert set(row.note_ids) <= before

    assert ids() == before
    backs = {back for _, _, back, _ in all_notes()}
    assert any(back.startswith("здание") for back in backs)
    assert any(back.startswith("пёс") for back in backs)


def test_a_word_whose_translation_changed_since_the_export_is_taken_over(tmp_path, reader, book):
    remember(reader, book, "Haus", "дом", "de")
    export_file(tmp_path, reader, "de", ["Haus"], "Deutsch")
    before = ids()

    look_up(reader, book, "Haus", "здание", "de")

    assert ids() == before


def test_only_the_word_first_note_exported_is_taken_and_the_others_added(reader, book):
    remember(reader, book, "Haus", "дом", "de")
    export_connect(reader, "de", ["Haus"], "Deutsch", shapes=(0,))
    (only,) = ids()

    row = look_up(reader, book, "Haus", "дом", "de")

    assert row.note_ids[0] == only
    assert len(ids()) == 3


def test_each_language_takes_its_own_decks_notes(reader, book):
    remember(reader, book, "Hand", "рука", "de")
    remember(reader, book, "Hand", "ладонь", "en")
    export_connect(reader, "de", ["Hand"], "Deutsch")
    export_connect(reader, "en", ["Hand"], "English")
    german = {i for i, *_, deck in all_notes() if deck == "Deutsch"}
    english = {i for i, *_, deck in all_notes() if deck == "English"}

    assert set(look_up(reader, book, "Hand", "рука", "de").note_ids) == german
    assert set(look_up(reader, book, "Hand", "ладонь", "en").note_ids) == english
    assert len(ids()) == 6


def test_only_another_languages_export_of_the_spelling_is_never_taken(reader, book):
    remember(reader, book, "Hand", "рука", "de")
    export_connect(reader, "de", ["Hand"], "Deutsch")
    german = ids()

    row = look_up(reader, book, "Hand", "ладонь", "en")

    assert not set(row.note_ids) & german
    assert len(ids()) == 6


def test_one_export_deck_of_two_languages_never_gives_away_the_other_languages_notes(reader, book):
    remember(reader, book, "Hand", "рука", "de")
    export_connect(reader, "de", ["Hand"], "Mixed")
    remember(reader, book, "Haus", "дом", "en")
    export_connect(reader, "en", ["Haus"], "Mixed")
    german = {i for i, front, *_ in all_notes() if "Hand" in front or "рука" in front}

    row = look_up(reader, book, "Hand", "ладонь", "en")

    assert not set(row.note_ids) & german
    assert german <= ids()


def test_a_word_in_nfd_takes_over_its_exported_notes(reader, book):
    nfd = unicodedata.normalize("NFD", "Über")
    remember(reader, book, nfd, "над", "de")
    export_connect(reader, "de", [nfd], "Deutsch")
    before = ids()

    look_up(reader, book, nfd, "над", "de")

    assert ids() == before


@pytest.mark.parametrize("term", ['say "hi"', "a\\b", "re:a.b"])
def test_awkward_phrases_take_over_their_notes(reader, book, term):
    remember(reader, book, term, "x")
    export_connect(reader, "en", [term], "English")
    before = ids()

    look_up(reader, book, term, "y")

    assert ids() == before


def test_a_cognate_whose_translation_changed_is_taken_over(reader, book):
    remember(reader, book, "Hotel", "Hotel", "de")
    export_connect(reader, "de", ["Hotel"], "Deutsch")
    before = ids()

    look_up(reader, book, "Hotel", "Hotel (Gebäude)", "de")

    assert ids() == before


def test_a_deck_name_with_search_characters_neither_fails_nor_widens(reader, book):
    remember(reader, book, "Haus", "дом", "de")
    remember(reader, book, "Haus", "house", "en")
    export_connect(reader, "de", ["Haus"], 'De "a_b*"')
    export_connect(reader, "en", ["Haus"], "Dexa_bc")
    english = {i for i, *_, deck in all_notes() if deck == "Dexa_bc"}

    row = look_up(reader, book, "Haus", "дом", "de")

    assert not set(row.note_ids) & english
    assert len(ids()) == 6


@pytest.mark.parametrize("move", ["rename", "subdeck"])
def test_another_languages_notes_in_an_unknown_deck_are_left_alone(reader, book, move):
    remember(reader, book, "fast", "почти", "de")
    export_connect(reader, "de", ["fast"], "Deutsch")
    german = ids()

    def relocate(collection):
        deck = collection.decks.by_name("Deutsch")
        if move == "rename":
            deck["name"] = "Renamed"
            collection.decks.save(deck)
        else:
            child = collection.decks.id("Deutsch::Inner")
            cards = [card for note in german for card in collection.get_note(note).card_ids()]
            collection.set_deck(cards, child)

    on_loop(relocate)

    row = look_up(reader, book, "fast", "быстрый", "en")

    assert not set(row.note_ids) & german
    assert german <= ids()


def test_a_word_exported_into_two_decks_of_its_language_is_taken_over(reader, book):
    remember(reader, book, "Haus", "дом", "de")
    export_connect(reader, "de", ["Haus"], "Deutsch one", shapes=(0, 1))
    export_connect(reader, "de", ["Haus"], "Deutsch two", shapes=(2,))
    before = ids()

    look_up(reader, book, "Haus", "дом", "de")

    assert ids() == before


def test_filtered_decks_and_other_note_types_are_never_taken(reader, book):
    remember(reader, book, "Hand", "рука", "de")
    export_connect(reader, "de", ["Hand"], "Deutsch")
    remember(reader, book, "Hand", "ладонь", "en")

    def clutter(collection):
        deck_id = collection.decks.id("English")
        basic = collection.new_note(collection.models.by_name("Basic"))
        basic["Front"], basic["Back"] = "Hand", "ладонь<br><br>Here is Hand now."
        collection.add_note(basic, deck_id)
        cloze = collection.new_note(collection.models.by_name("Cloze"))
        cloze["Text"] = "{{c1::Hand}} (ладонь)"
        collection.add_note(cloze, deck_id)
        filtered = collection.decks.new_filtered("Custom Study Session")
        config = collection.sched.get_or_create_filtered_deck(filtered)
        config.config.search_terms[0].search = "deck:Deutsch"
        collection.sched.add_or_update_filtered_deck(config)

    WordsExport.objects.create(
        user=reader,
        language=Language.objects.get(google_code="en"),
        word_count=1,
        deck_name="English",
        export_format="ankiConnect",
    )
    on_loop(clutter)
    before = ids()

    row = look_up(reader, book, "Hand", "ладонь", "en")

    assert not set(row.note_ids) & before
    assert len(ids()) == len(before) + 3
