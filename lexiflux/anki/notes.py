"""What a word's notes look like inside the collection, and the pylib calls that shape them."""

import hashlib
import logging
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from anki.collection import Collection
from anki.notes import Note as AnkiNote
from anki.notes import NoteId

NOTE_TYPE_NAME = "Lexiflux Translation Model"
FIELD_NAMES = ("Front", "Back")
TEMPLATE_NAMES = ("Card 1",)
_TEMPLATES: tuple[tuple[str, str, str], ...] = (
    ("Card 1", "{{Front}}", "{{FrontSide}}<hr id='answer'>{{Back}}"),
)
_CSS = (
    ".card { font-family: arial; font-size: 20px; "
    "text-align: center; color: black; background-color: white; }"
)
MEDIA_NAME_LIMIT = 120
STAGING_DIR = "lexiflux-staging"
# The field of each of a word's three notes that shows the word, and so carries its recording.
SOUND_FIELDS = ("Front", "Back", "Back")

logger = logging.getLogger(__name__)


class AnkiError(RuntimeError):
    """A card could not be safely stored in the collection."""


class MisconfiguredNoteTypeError(AnkiError):
    """The existing Lexiflux note type is incompatible with this version."""

    def __init__(self) -> None:
        super().__init__(
            f"note type {NOTE_TYPE_NAME} is misconfigured — fix or delete it in Anki",
        )


@dataclass(frozen=True)
class WordKey:
    language: str
    term: str


@dataclass(frozen=True)
class WordRow:
    """What lexiflux knows about one word's notes: its state row."""

    key: WordKey
    # (Front, Back) of the word-first note, the blank note and the translation-first note.
    fields: tuple[tuple[str, str], ...]
    deck: str
    note_ids: tuple[int, ...] | None = None
    recording: str = ""
    reached_ankiweb: bool = False
    changed_since: bool = False
    notes_behind: bool = False
    notes_written_at: float | None = None


def ensure_note_type(collection: Collection) -> dict:
    models = collection.models
    existing = models.by_name(NOTE_TYPE_NAME)
    if existing is not None:
        fields = tuple(field["name"] for field in existing["flds"])
        templates = tuple(template["name"] for template in existing["tmpls"])
        if fields != FIELD_NAMES or templates != TEMPLATE_NAMES:
            logger.warning(
                "note type %s has fields %s and templates %s; expected %s and %s",
                NOTE_TYPE_NAME,
                fields,
                templates,
                FIELD_NAMES,
                TEMPLATE_NAMES,
            )
            raise MisconfiguredNoteTypeError
        return existing

    model = models.new(NOTE_TYPE_NAME)
    for name in FIELD_NAMES:
        models.add_field(model, models.new_field(name))
    for name, front, back in _TEMPLATES:
        template = models.new_template(name)
        template["qfmt"] = front
        template["afmt"] = back
        models.add_template(model, template)
    model["css"] = _CSS
    models.add(model)
    created = models.by_name(NOTE_TYPE_NAME)
    if created is None:
        raise RuntimeError(f"Anki did not create the {NOTE_TYPE_NAME} note type")
    return created


def ensure_deck(collection: Collection, deck: str) -> int:
    deck_id = collection.decks.id(deck)
    if deck_id is None:
        raise AnkiError(f"could not create Anki deck {deck!r}")
    return int(deck_id)


def with_children(collection: Collection, deck_ids: Iterable[int]) -> list[int]:
    # A deck clause `did:` leaves out child decks.
    return sorted(
        {
            int(child)
            for deck_id in deck_ids
            for child in collection.decks.deck_and_child_ids(deck_id)  # type: ignore[arg-type]
        },
    )


def note_or_none(collection: Collection, note_id: int) -> AnkiNote | None:
    try:
        return collection.get_note(NoteId(note_id))
    except Exception:  # noqa: BLE001 - pylib raises NotFoundError for a deleted note.
        return None


def has_lexiflux_notes(collection: Collection) -> bool:
    return any(
        model["name"].startswith(NOTE_TYPE_NAME) and collection.models.use_count(model)
        for model in collection.models.all()
    )


def note_fields(row: WordRow, index: int) -> tuple[str, str]:
    front, back = row.fields[index]
    if not row.recording:
        return front, back
    tag = f" [sound:{row.recording}]"
    return (front + tag, back) if SOUND_FIELDS[index] == "Front" else (front, back + tag)


def update_notes(collection: Collection, row: WordRow, note_ids: Iterable[int]) -> None:
    for index, note_id in enumerate(row.note_ids or ()):
        if note_id not in note_ids:
            continue
        note = note_or_none(collection, note_id)
        if note is None:
            # The reader deleted it; lexiflux never re-adds a note it has written.
            continue
        fields = list(note_fields(row, index))
        if note.fields != fields:
            note.fields = fields
            collection.update_note(note)


_SOUND_TAG = re.compile(r" ?\[sound:[^\]]*\]")


def strip_sound(value: str) -> str:
    return _SOUND_TAG.sub("", value)


def nfc(value: str) -> str:
    return unicodedata.normalize("NFC", value)


def _sounds(value: str) -> list[str]:
    return re.findall(r"\[sound:([^\]]*)\]", value)


def recording_of(notes: list[AnkiNote | None], language: str) -> str:
    prefix = f"lexiflux-{language}-"
    for note in notes:
        if note is None:
            continue
        for value in note.fields:
            for name in _sounds(value):
                if name.startswith(prefix):
                    return name
    return ""


def search_term(term: str) -> str:
    return _query_value(term).translate(_SEARCH_WILDCARDS).replace(":", "\\:")


@dataclass
class _Shapes:
    word_first: list[AnkiNote] = field(default_factory=list)
    blank: list[AnkiNote] = field(default_factory=list)
    translation_first: list[AnkiNote] = field(default_factory=list)
    cognates: list[AnkiNote] = field(default_factory=list)


def find_shapes(
    collection: Collection,
    term: str,
    deck_ids: list[int] | None,
    exclude: set[int],
    *,
    exclude_decks: Sequence[int] = (),
) -> list[AnkiNote | None]:
    """The word-first, blank and translation-first notes of a term in the given decks, or, with
    deck_ids None, in every deck except exclude_decks."""
    term = nfc(term)
    value = search_term(term)
    # Deck ids only, never names: a name may break or widen the search; did: must be parenthesised.
    if deck_ids is not None:
        decks = f"(did:{','.join(str(deck) for deck in deck_ids)})"
    elif exclude_decks:
        decks = f"-(did:{','.join(str(deck) for deck in exclude_decks)})"
    else:
        decks = ""
    queries = (
        f'{decks} ("Front:{value}" OR "Front:{value} [sound:*")',
        f'{decks} "Back:{value} (*"',
        f'{decks} "Back:{value}<br><br>*"',
    )
    found = _Shapes()
    seen: set[int] = set()
    for query in queries:
        for note_id in collection.find_notes(query):
            if int(note_id) in exclude or int(note_id) in seen:
                continue
            note = collection.get_note(note_id)
            if not _is_lexiflux_note(collection, note):
                continue
            seen.add(int(note_id))
            _classify(note, term, found)
    return _pick(found)


def _is_lexiflux_note(collection: Collection, note: AnkiNote) -> bool:
    model = collection.models.get(note.mid)
    if model is None or not model["name"].startswith(NOTE_TYPE_NAME):
        return False
    return tuple(field["name"] for field in model["flds"]) == FIELD_NAMES


def _sentence_has(back: str, term: str) -> bool:
    _head, separator, sentence = back.partition("<br><br>")
    return bool(separator) and term in sentence


def _classify(note: AnkiNote, term: str, found: _Shapes) -> None:
    front = nfc(strip_sound(note["Front"]))
    back = nfc(strip_sound(note["Back"]))
    prefix = f"{term}<br><br>"
    if front == term and back.startswith(prefix):
        found.cognates.append(note)
    elif front == term and _sentence_has(back, term):
        found.word_first.append(note)
    elif back.startswith(f"{term} ("):
        found.blank.append(note)
    elif back.startswith(prefix) and front != term and _sentence_has(back, term):
        found.translation_first.append(note)


def _pick(found: _Shapes) -> list[AnkiNote | None]:
    def newest(notes: list[AnkiNote]) -> AnkiNote | None:
        return max(notes, key=lambda note: note.mod, default=None)

    word_first = newest(found.word_first)
    translation_first = newest(found.translation_first)
    cognates = sorted(found.cognates, key=lambda note: note.id)
    if word_first is None and cognates:
        word_first = cognates.pop(0)
    if translation_first is None and cognates:
        translation_first = cognates.pop(0)
    return [word_first, newest(found.blank), translation_first]


def media_name(language: str, term: str) -> str:
    slug = re.sub(r"[\W_]+", "-", term.casefold()).strip("-")
    digest = hashlib.sha1(term.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
    head = f"lexiflux-{language}-"
    tail = f"-{digest}.wav"
    room = MEDIA_NAME_LIMIT - len(head.encode("utf-8")) - len(tail.encode("utf-8"))
    while len(slug.encode("utf-8")) > room:
        slug = slug[:-1]
    return f"{head}{slug.rstrip('-')}{tail}"


def add_media(collection: Collection, language: str, term: str, audio: bytes) -> str:
    staging_dir = Path(collection.path).parent / STAGING_DIR
    staging_dir.mkdir(exist_ok=True)
    staged = staging_dir / media_name(language, term)
    staged.write_bytes(audio)
    try:
        return collection.media.add_file(str(staged))
    finally:
        staged.unlink(missing_ok=True)


# `*` and `_` are wildcards in an Anki search, inside quotes as well as outside.
_SEARCH_WILDCARDS = str.maketrans({"*": r"\*", "_": r"\_"})


def _query_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')
