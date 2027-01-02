"""Views for the translation and the articles."""

import itertools
import logging
from typing import NamedTuple

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.http import require_POST
from pydantic import BaseModel, Field, ValidationError

from lexiflux.anki.notes import nfc
from lexiflux.api import ViewGetParamsModel, get_params
from lexiflux.auth import smart_login_required
from lexiflux.custom_user import get_custom_user
from lexiflux.language.articles import article_events, get_lexical_article, languages_error
from lexiflux.language.follow_up import (
    Exchange,
    FollowUpRefusedError,
    follow_up_prompt,
    follow_up_request,
    stream_follow_up,
)
from lexiflux.language.history import remember_lookup
from lexiflux.language.term_context import TermContext, term_context
from lexiflux.models import Book, BookPage, CustomUser, LanguagePreferences, LexicalArticle
from lexiflux.speech import worker
from lexiflux.views.json_api import ndjson_response

logger = logging.getLogger(__name__)

# Of the settings that gave the answer: the app may not know them yet.
VERSION_HEADER = "X-Lexiflux-Settings"
# Transport guards only, well above the limits the reader is told about.
MAX_ARTICLE_INPUT = 100_000
MAX_QUESTION_INPUT = 10_000
MAX_EXCHANGES_INPUT = 200


class TranslateGetParams(ViewGetParamsModel):
    """GET params for the /translate."""

    word_ids: str = ""
    book_code: str = Field(..., min_length=1)
    book_page_number: int = Field(..., ge=1)
    lexical_article: str = Field(
        ...,
        description="Id of the lexical article; '0' for inline",
    )


class Selection(NamedTuple):
    page: BookPage
    word_ids: list[int]
    context: TermContext


def _parse_word_ids(word_ids: str) -> list[int]:
    return [int(_id) for _id in word_ids.split(".")]


def _selection(user: CustomUser, book_code: str, page_number: int, word_ids: str) -> Selection:
    """The middleware answers a `ValueError` with 400 and its text."""
    book = Book.get_if_can_be_read(user, code=book_code)
    page = book.pages.get(number=page_number)
    ids = _parse_word_ids(word_ids)
    if not page.word_sentence_mapping.keys() >= set(ids):
        raise ValueError("The selected words are not on this page. Reload the page.")
    return Selection(page, ids, term_context(page, ids))


@smart_login_required
@get_params(TranslateGetParams)
def translate(request: HttpRequest, params: TranslateGetParams) -> HttpResponse:
    if params.lexical_article != "0":
        return JsonResponse(
            {"error": "Articles are served by /translate/stream", "pronounce": False},
            status=400,
        )
    user = get_custom_user(request)
    selection = _selection(user, params.book_code, params.book_page_number, params.word_ids)
    book = selection.page.book

    language_preferences = LanguagePreferences.get_or_create_language_preferences(
        user,
        book.language,  # type: ignore[arg-type]
    )
    term_text = selection.context.word
    logger.info(f"Selected text: {term_text}")

    if term_text.strip() == "":
        return JsonResponse({"error": "Selected text is empty", "pronounce": False}, status=400)

    result = get_lexical_article(
        language_preferences.inline_translation_type,
        language_preferences.inline_translation_parameters,
        selection.context,
        selection.page,
        language_preferences,
        user,
    )
    if result.get("error"):
        return JsonResponse({**result, "pronounce": False})

    result["article"] = result["article"].split("<hr>")[0]
    result["pronounce"] = worker.has_voice(book.language_id)
    remember_lookup(
        selection.page,
        selection.word_ids,
        selection.context,
        result.pop("translation", result["article"]),
        language_preferences,
        user,
    )
    return JsonResponse(result, headers={VERSION_HEADER: language_preferences.inline_version})


@smart_login_required
@get_params(TranslateGetParams)
def pronounce(request: HttpRequest, params: TranslateGetParams) -> HttpResponse:
    user = get_custom_user(request)
    selection = _selection(user, params.book_code, params.book_page_number, params.word_ids)
    book = selection.page.book
    term = nfc(selection.context.word)
    if term.strip() == "":
        return JsonResponse({"error": "Selected text is empty"}, status=400)
    if not worker.has_voice(book.language_id):
        return JsonResponse({"error": "No pronunciation for this language"}, status=404)

    audio = worker.WORKER.speak_now(book.language_id, term, worker.PLAY_WAIT_SECONDS)
    if audio is None:
        return HttpResponse(status=503)
    response = HttpResponse(audio, content_type="audio/wav")
    response["Cache-Control"] = "private, max-age=86400"
    return response


@smart_login_required
@get_params(TranslateGetParams)
def translate_stream(request: HttpRequest, params: TranslateGetParams) -> HttpResponse:
    user = get_custom_user(request)
    selection = _selection(user, params.book_code, params.book_page_number, params.word_ids)
    book = selection.page.book
    language_preferences = LanguagePreferences.get_or_create_language_preferences(
        user,
        book.language,  # type: ignore[arg-type]
    )
    if selection.context.word.strip() == "":
        return JsonResponse({"error": "Selected text is empty"}, status=400)

    article = _own_article(language_preferences, params.lexical_article)
    if article is None:
        return JsonResponse({"error": "Lexical article not found"}, status=404)

    events = article_events(
        article.type,
        article.parameters,
        selection.context,
        selection.page,
        language_preferences,
        user,
    )
    response = ndjson_response(events)
    response[VERSION_HEADER] = article.version
    return response


def _own_article(preferences: LanguagePreferences, article_id: str | int) -> LexicalArticle | None:
    if not str(article_id).isdecimal():
        return None
    return preferences.lexical_articles.filter(pk=int(article_id)).first()  # type: ignore[attr-defined]


class FollowUpExchangeBody(BaseModel):
    question: str = Field(max_length=MAX_QUESTION_INPUT)
    answer: str = Field(max_length=MAX_ARTICLE_INPUT)


class FollowUpBody(BaseModel):
    book_code: str = Field(min_length=1)
    book_page_number: int = Field(ge=1)
    word_ids: str = Field(min_length=1)
    lexical_article: int = Field(ge=1)
    article: str = Field(max_length=MAX_ARTICLE_INPUT)
    exchanges: list[FollowUpExchangeBody] = Field(
        default_factory=list,
        max_length=MAX_EXCHANGES_INPUT,
    )
    question: str = Field(max_length=MAX_QUESTION_INPUT)


@smart_login_required
@require_POST  # type: ignore[misc]
def ask_follow_up(request: HttpRequest) -> HttpResponse:
    try:
        body = FollowUpBody.model_validate_json(request.body)
        _parse_word_ids(body.word_ids)
    except (ValidationError, ValueError):
        return JsonResponse(
            {"error": "The question could not be read. Reload the page."},
            status=400,
        )
    user = get_custom_user(request)
    selection = _selection(user, body.book_code, body.book_page_number, body.word_ids)
    book = selection.page.book
    language_preferences = LanguagePreferences.get_or_create_language_preferences(
        user,
        book.language,  # type: ignore[arg-type]
    )
    if error := languages_error(selection.page, language_preferences):
        return JsonResponse({"error": error}, status=400)
    article = _own_article(language_preferences, body.lexical_article)
    if article is None:
        return JsonResponse({"error": "Lexical article not found"}, status=404)
    if not article.takes_follow_ups:
        return JsonResponse({"error": "Only AI articles take questions"}, status=400)
    req = follow_up_request(
        word=selection.context.word,
        sentence=selection.context.sentence,
        text_language=book.language.name,
        user_language=language_preferences.user_language.name,
        article_title=article.title,
        article=body.article,
        question=body.question,
        exchanges=[Exchange(turn.question, turn.answer) for turn in body.exchanges],
        user=user,
    )
    try:
        prompt = follow_up_prompt(req)
    except FollowUpRefusedError as exc:
        return JsonResponse({"error": str(exc)}, status=413 if exc.too_large else 400)
    events = (event.to_dict() for event in stream_follow_up(req, prompt))
    return ndjson_response(itertools.chain(events, [{"event": "done"}]))
