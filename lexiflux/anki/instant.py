"""Instant Anki: every remembered lookup becomes three notes in the reader's AnkiWeb collection."""

import logging
from typing import Any

from django.db import transaction

from lexiflux.anki import accounts, loop, registry
from lexiflux.anki.store import WordKey, nfc
from lexiflux.models import AnkiWebAccount, AnkiWord, LanguagePreferences, TranslationHistory
from lexiflux.speech import worker

logger = logging.getLogger(__name__)

WRITE_TIMEOUT_SECONDS = 600.0

# The last failed write per account, for the Anki page; a successful write clears it.
write_errors: dict[str, str] = {}


def card_fields(history: TranslationHistory) -> tuple[tuple[str, str], ...]:
    """The export's three notes: word → translation, sentence with a blank, translation → word."""
    term, translation = history.term, history.translation
    parts = history.context.split(TranslationHistory.CONTEXT_MARK)
    if len(parts) >= 3:  # noqa: PLR2004 - before the term, the term's place, after it.
        start, end = parts[1], parts[2]
        sentence = f"{start}{term}{end}"
        blank = f"{start}__({translation})___{end}"
    else:
        sentence = history.context
        blank = sentence
    return (
        (term, f"{translation}<br><br>{sentence}"),
        (blank, f"{term} ({translation})<br><br>{sentence}"),
        (translation, f"{term}<br><br>{sentence}"),
    )


def deck_of(preferences: LanguagePreferences) -> str:
    return preferences.anki_deck.strip() or f"Lexiflux - {preferences.language.name}"


def remember(
    history: TranslationHistory,
    preferences: LanguagePreferences,
    user: Any,
) -> tuple[str, WordKey] | None:
    """Record the word's state row for the user's AnkiWeb account; None when nothing is due."""
    if not preferences.anki_instant:
        return None
    login = accounts.login_of(user)
    if login is None:
        return None
    account = AnkiWebAccount.objects.get(username=login.account)
    key = WordKey(history.source_language_id, nfc(history.term))
    fields = [list(pair) for pair in card_fields(history)]
    deck = deck_of(preferences)
    with transaction.atomic():
        word, created = AnkiWord.objects.select_for_update().get_or_create(
            account=account,
            language_id=key.language,
            term=key.term,
            defaults={"fields": fields, "deck": deck, "user": user},
        )
        if not created:
            word.fields = fields
            word.user = user
            if word.note_ids is None:
                word.deck = deck
            else:
                word.notes_behind = True
            word.save(update_fields=["fields", "user", "deck", "notes_behind"])
    if word.recording == "" and worker.has_voice(key.language):
        worker.WORKER.queue(login.account, key)
    return login.account, key


def after_lookup(
    history: TranslationHistory,
    preferences: LanguagePreferences,
    user: Any,
    in_background: Any,
) -> None:
    due = remember(history, preferences, user)
    if due is not None:
        in_background(lambda: write(*due))


def after_history_translation(history_id: int) -> None:
    """The background LLM translation changed a history entry: refresh its word's notes."""
    history = (
        TranslationHistory.objects.select_related("source_language", "user")
        .filter(pk=history_id)
        .first()
    )
    if history is None:
        return
    preferences = LanguagePreferences.get_or_create_language_preferences(
        history.user,
        history.source_language,
    )
    due = remember(history, preferences, history.user)
    if due is not None:
        write(*due)


def write(account: str, key: WordKey) -> None:
    try:
        loop.run(_write(account, key), timeout=WRITE_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - the word stays pending or behind and is retried.
        write_errors[account] = str(exc)
        logger.warning("could not write the Anki notes of %r: %s", key.term, exc)
    else:
        write_errors.pop(account, None)


async def _write(account: str, key: WordKey) -> None:
    store = await registry.store_for(
        account,
        accounts.make_store(account),
        still_wanted=lambda: accounts.DjangoPersistence(account).credentials() is not None,
    )
    if store is not None:
        await store.write_word(key)
