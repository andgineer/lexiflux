"""Book chat: questions about the book the reader is reading."""

import itertools
from collections.abc import Iterator
from typing import Any

from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.http import require_GET, require_POST
from pydantic import BaseModel, Field, ValidationError

from lexiflux.auth import smart_login_required
from lexiflux.custom_user import get_custom_user
from lexiflux.language.book_chat import web_search
from lexiflux.language.book_chat.book_text import ScopeRefusedError, WordPos
from lexiflux.language.book_chat.chat import ask_book
from lexiflux.language.book_chat.meaning import index as meaning_index
from lexiflux.language.book_chat.meaning import runtime as meaning_runtime
from lexiflux.language.book_chat.prompt import (
    MAX_TURNS_READ,
    BookChatRefusedError,
    BookChatRequest,
    Turn,
    turn_prompt,
)
from lexiflux.language.book_chat.scope import resolve_scope
from lexiflux.models import Book, LanguagePreferences
from lexiflux.views.lexical_views import ndjson_response


class WordRangeBody(BaseModel):
    first: int = Field(ge=0)
    last: int = Field(ge=0)


class WordPosBody(BaseModel):
    page: int = Field(ge=1)
    word: int = Field(ge=0)


class BookChatTurnBody(BaseModel):
    question: str
    answer: str
    last_word: WordPosBody | None
    spoilers: bool


class BookChatBody(BaseModel):
    book_code: str = Field(min_length=1)
    page: int = Field(ge=1)
    visible: WordRangeBody | None = None
    selection: WordRangeBody | None = None
    question: str
    turns: list[BookChatTurnBody] = Field(default_factory=list)
    spoilers: bool = False
    web: bool = False


def _range(body: WordRangeBody | None) -> tuple[int, int] | None:
    return None if body is None else (body.first, body.last)


def _word_pos(body: WordPosBody | None) -> WordPos | None:
    return None if body is None else WordPos(body.page, body.word)


def _scope_event(req: BookChatRequest) -> dict[str, Any]:
    last_word = req.scope.last_word
    return {
        "event": "scope",
        "last_word": None if last_word is None else last_word.to_dict(),
        "spoilers": req.scope.spoilers,
        "web": req.web_offered,
    }


class _RefusedError(Exception):
    def __init__(self, detail: str, status: int) -> None:
        super().__init__(detail)
        self.status = status


def _readable_book(user: Any, code: str) -> Book:
    try:
        book = Book.get_if_can_be_read(user, code=code)
    except ObjectDoesNotExist as exc:
        raise _RefusedError("This book is not in the library.", 404) from exc
    except PermissionDenied as exc:
        raise _RefusedError("This book is not shared with you.", 403) from exc
    if not book.language:
        raise _RefusedError("Error: Book language is not set", 400)
    return book


def _chat_request(user: Any, body: BookChatBody) -> BookChatRequest:
    book = _readable_book(user, body.book_code)
    preferences = LanguagePreferences.get_or_create_language_preferences(user, book.language)
    if not preferences.user_language:
        raise _RefusedError("Error: User language is not set", 400)
    try:
        scope = resolve_scope(
            book,
            body.page,
            _range(body.visible),
            _range(body.selection),
            spoilers=body.spoilers,
        )
    except ScopeRefusedError as exc:
        raise _RefusedError(str(exc), 400) from exc
    return BookChatRequest(
        scope=scope,
        title=book.title,
        author=book.author.name,
        text_language=book.language.name,  # type: ignore[union-attr]
        user_language=preferences.user_language.name,
        question=body.question.strip(),
        turns=tuple(
            Turn(
                turn.question.strip(),
                turn.answer.strip(),
                None
                if turn.last_word is None
                else WordPos(turn.last_word.page, turn.last_word.word),
                turn.spoilers,
            )
            for turn in body.turns[-MAX_TURNS_READ:]
            if turn.question.strip() and turn.answer.strip()
        ),
        web=body.web,
        web_key=web_search.brave_key(user.id) if body.web else None,
        meaning_search=meaning_runtime.supported() and meaning_index.ready(book),
        user=user,
    )


@smart_login_required
@require_POST  # type: ignore[misc]
def ask_book_chat(request: HttpRequest) -> HttpResponse:
    try:
        body = BookChatBody.model_validate_json(request.body)
    except ValidationError:
        return JsonResponse(
            {"error": "The question could not be read. Reload the page."},
            status=400,
        )
    try:
        req = _chat_request(get_custom_user(request), body)
        prompt = turn_prompt(req)
    except _RefusedError as exc:
        return JsonResponse({"error": str(exc)}, status=exc.status)
    except BookChatRefusedError as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    meaning_index.BUILDER.request(req.scope.text.book)
    events: Iterator[dict[str, Any]] = itertools.chain(
        [_scope_event(req)],
        ask_book(req, prompt),
        [{"event": "done"}],
    )
    return ndjson_response(events)


def _meaning_book(request: HttpRequest, code: str) -> Book:
    return _readable_book(get_custom_user(request), code)


@smart_login_required
@require_GET  # type: ignore[misc]
def meaning_search_status(request: HttpRequest) -> HttpResponse:
    try:
        book = _meaning_book(request, request.GET.get("book-code", ""))
    except _RefusedError as exc:
        return JsonResponse({"error": str(exc)}, status=exc.status)
    return JsonResponse(meaning_index.BUILDER.status(book))


@smart_login_required
@require_POST  # type: ignore[misc]
def retry_meaning_search(request: HttpRequest) -> HttpResponse:
    try:
        book = _meaning_book(request, request.POST.get("book-code", ""))
    except _RefusedError as exc:
        return JsonResponse({"error": str(exc)}, status=exc.status)
    meaning_index.BUILDER.retry(book)
    return JsonResponse(meaning_index.BUILDER.status(book))
