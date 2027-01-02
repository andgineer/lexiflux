"""The vocabulary history: what is remembered of each popup lookup."""

import logging
import threading
from collections.abc import Callable
from functools import partial
from typing import Any

import django.utils.timezone
from django.conf import settings
from django.db import connection

from lexiflux.anki import instant
from lexiflux.language.llm import (
    POOL_UNAVAILABLE_ERRORS,
    InlineTranslationRequest,
    ask_inline_translation,
)
from lexiflux.language.term_context import (
    TermContext,
    sentences_word_ids,
    term_context,
    words_span,
)
from lexiflux.language.translation import AVAILABLE_TRANSLATORS, LLM_TRANSLATOR
from lexiflux.models import Book, BookPage, CustomUser, LanguagePreferences, TranslationHistory

logger = logging.getLogger(__name__)

HISTORY_CONTEXT_WORDS = 10


def remember_lookup(  # noqa: PLR0913
    book_page: BookPage,
    term_word_ids: list[int],
    context: TermContext,
    translation: str,
    language_preferences: LanguagePreferences,
    user: CustomUser,
) -> None:
    book = book_page.book
    translator = _inline_translator(language_preferences)
    history_context = get_context_for_translation_history(book_page, term_word_ids)
    history = _remember(
        context.word,
        translation,
        translator,
        history_context,
        book,
        language_preferences,
        user,
    )
    _to_anki(history, language_preferences, user)
    if _is_dictionary(translator) and not _translated_in(history, history_context):
        in_background(
            partial(
                _history_from_llm,
                history.pk,
                history.last_lookup,
                InlineTranslationRequest(
                    word=context.word,
                    passage=context.passage,
                    text_language=book.language.name,
                    user_language=language_preferences.user_language.name,
                    user=user,
                ),
                history_context,
                book.pk,
            ),
        )


def _to_anki(
    history: TranslationHistory,
    preferences: LanguagePreferences,
    user: CustomUser,
) -> None:
    try:
        instant.after_lookup(history, preferences, user, in_background)
    except Exception:
        # Anki never costs the reader the popup.
        logger.exception("Could not record %r for Anki", history.term)


def _inline_translator(language_preferences: LanguagePreferences) -> str | None:
    if language_preferences.inline_translation_type != "Dictionary":
        return None
    return language_preferences.inline_translation_parameters.get("dictionary")


def _is_dictionary(translator: str | None) -> bool:
    return translator in AVAILABLE_TRANSLATORS and translator != LLM_TRANSLATOR


def _translated_in(history: TranslationHistory, history_context: str) -> bool:
    return history.translation_from_llm and history.context == history_context


def _remember(  # noqa: PLR0913
    term_text: str,
    translation: str,
    translator: str | None,
    history_context: str,
    book: Book,
    language_preferences: LanguagePreferences,
    user: CustomUser,
) -> TranslationHistory:
    from_llm = translator == LLM_TRANSLATOR
    history, created = TranslationHistory.objects.get_or_create(
        term=term_text,
        source_language=book.language,
        user=user,
        defaults={
            "translation": translation,
            "translation_from_llm": from_llm,
            "target_language": language_preferences.user_language,
            "context": history_context,
            "book": book,
        },
    )
    if created:
        return history
    keeps_llm_translation = (
        _is_dictionary(translator)
        and history.translation_from_llm
        and history.target_language_id == language_preferences.user_language_id
    )
    # A kept LLM translation stays with its passage; the new passage comes with the new answer.
    if not keeps_llm_translation:
        history.translation = translation
        history.translation_from_llm = from_llm
        history.target_language = language_preferences.user_language
        history.context = history_context
        history.book = book
    history.lookup_count += 1
    history.last_lookup = django.utils.timezone.now()
    history.save()
    return history


def _history_from_llm(
    history_id: int,
    last_lookup: Any,
    request: InlineTranslationRequest,
    history_context: str,
    book_id: int,
) -> None:
    try:
        answer = ask_inline_translation(request)
    except POOL_UNAVAILABLE_ERRORS as e:
        logger.warning("History translation of %r failed: %r", request.word, e)
        return  # the next lookup of the word asks again
    except Exception:
        logger.exception("History translation of %r failed", request.word)
        return
    if answer:
        # A later lookup of the word, in another passage, has its own translation coming.
        updated = TranslationHistory.objects.filter(
            pk=history_id,
            last_lookup=last_lookup,
        ).update(
            translation=answer.split("\n", 1)[0],
            translation_from_llm=True,
            context=history_context,
            book_id=book_id,
        )
        if updated == 1:
            try:
                instant.after_history_translation(history_id)
            except Exception:
                logger.exception("Could not refresh the Anki notes of %r", request.word)


def _closing_connection(work: Callable[[], None]) -> None:
    try:
        work()
    except Exception:
        logger.exception("Background work failed")
    finally:
        # A thread's database connection is its own and would otherwise stay open.
        connection.close()


def in_background(work: Callable[[], None]) -> None:
    if not settings.HISTORY_TRANSLATION_IN_BACKGROUND:
        work()
        return
    threading.Thread(
        target=_closing_connection,
        args=(work,),
        name="history-translation",
        daemon=True,
    ).start()


def get_context_for_translation_history(book_page: BookPage, term_word_ids: list[int]) -> str:
    text = book_page.content
    mapping = book_page.word_sentence_mapping
    last_word = len(book_page.words) - 1
    context = term_context(book_page, term_word_ids)

    context_start, context_end = words_span(
        book_page,
        sentences_word_ids(
            book_page,
            mapping[max(0, term_word_ids[0] - HISTORY_CONTEXT_WORDS)],
            mapping[min(last_word, term_word_ids[-1] + HISTORY_CONTEXT_WORDS)],
        ),
    )
    sentence_start, sentence_end = context.sentence_span
    term_start, term_end = context.term_span
    mark = TranslationHistory.CONTEXT_MARK
    return (
        f"{text[context_start:sentence_start]}{mark}"
        f"{text[sentence_start:term_start]}{mark}"
        f"{text[term_end:sentence_end]}{mark}"
        f"{text[sentence_end:context_end]}"
    )
