"""Common utilities for Anki export operations."""

from typing import Any

from lexiflux.models import TranslationHistory

NOTES_PER_TERM = 3


def sentence_with(context: str, word: str) -> str:
    """The remembered sentence with the word in the term's place, or as it is without marks."""
    match context.split(TranslationHistory.CONTEXT_MARK):
        case [_, before, after, *_]:
            return f"{before}{word}{after}"
    return context


def card_fields(history: TranslationHistory) -> tuple[tuple[str, str], ...]:
    """Three notes: word → translation, sentence with a blank, translation → word."""
    term, translation = history.term, history.translation
    sentence = sentence_with(history.context, term)
    blank = sentence_with(history.context, f"__({translation})___")
    return (
        (term, f"{translation}<br><br>{sentence}"),
        (blank, f"{term} ({translation})<br><br>{sentence}"),
        (translation, f"{term}<br><br>{sentence}"),
    )


def create_anki_notes_data(
    term: TranslationHistory,
    model_name: str,
    deck_name: str,
) -> list[dict[str, Any]]:
    """Create Anki notes data for a given term."""
    return [
        {
            "deckName": deck_name,
            "modelName": model_name,
            "fields": {"Front": front, "Back": back},
            "tags": ["lexiflux"],
        }
        for front, back in card_fields(term)
    ]


def get_anki_model_config(model_name: str) -> dict[str, Any]:
    """Get the configuration for the Anki model."""
    return {
        "modelName": model_name,
        "inOrderFields": ["Front", "Back"],
        "css": (
            ".card { font-family: arial; font-size: 20px; "
            "text-align: center; color: black; background-color: white; }"
        ),
        "cardTemplates": [
            {
                "Name": "Card 1",
                "Front": "{{Front}}",
                "Back": "{{FrontSide}}<hr id='answer'>{{Back}}",
            },
        ],
    }
