"""Where each of the reader's devices stopped in a book."""

import json
import math
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from django.db import transaction
from django.http import HttpRequest, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from lexiflux.auth import api_login_required
from lexiflux.custom_user import get_custom_user
from lexiflux.models import Book, CustomUser, DevicePlace, ReadingLoc

MAX_HISTORY = 100
MAX_KNOWN_MOVES = 100
MAX_SEQ = 2**53 - 1  # the largest integer a browser counts exactly
MAX_DB_INT = 2**31 - 1
MAX_AGE_MS = 100 * 365 * 24 * 3600 * 1000


def _integer(value: Any, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{value!r} is not an integer from {low} to {high}")
    return value


def _number(value: Any) -> float:
    if type(value) is int or (type(value) is float and math.isfinite(value)):
        return value
    raise ValueError(f"{value!r} is not a number")


def _move(value: Any) -> UUID:
    if not isinstance(value, str):
        raise TypeError(f"{value!r} is not a move id")
    return UUID(value)


def _known_moves(value: Any) -> set[UUID]:
    if not isinstance(value, list) or len(value) > MAX_KNOWN_MOVES:
        raise ValueError(f"known_moves is not a list of at most {MAX_KNOWN_MOVES} move ids")
    return {_move(move) for move in value}


def _place(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise TypeError(f"{data!r} is not a place")
    scroll = _number(data.get("scroll"))
    if not 0 <= scroll <= 1:
        raise ValueError(f"scroll {scroll} is not from 0 to 1")
    return {
        "page": _integer(data.get("page"), 1, MAX_DB_INT),
        "word": _integer(data.get("word"), -1, MAX_DB_INT),
        "scroll": scroll,
    }


def _moment(now: datetime, age_ms: Any) -> datetime:
    return now - timedelta(milliseconds=min(max(_number(age_ms), 0), MAX_AGE_MS))


def _row_fields(body: dict[str, Any], now: datetime) -> dict[str, Any]:
    history = body.get("history")
    if not isinstance(history, list) or not 1 <= len(history) <= MAX_HISTORY:
        raise ValueError(f"history is not a list of 1 to {MAX_HISTORY} places")
    device_name = body.get("device_name")
    if not isinstance(device_name, str):
        raise TypeError("device_name is not a string")
    return {
        **_place(body),
        "move": _move(body.get("move")),
        "seq": _integer(body.get("seq"), 1, MAX_SEQ),
        "history": [_place(entry) for entry in history],
        "current": _integer(body.get("current"), 0, len(history) - 1),
        "device_name": device_name[:100],
        "read_at": _moment(now, body.get("age_ms")),
    }


def _stored(place: DevicePlace) -> dict[str, Any]:
    return {
        "move": str(place.move),
        "seq": place.seq,
        "page": place.page,
        "word": place.word,
        "scroll": place.scroll,
        "history": place.history,
        "current": place.current,
    }


def _all_places(user: CustomUser, book: Book) -> list[dict[str, Any]]:
    now = timezone.now()
    return [
        {
            **_stored(place),
            "device": str(place.device),
            "device_name": place.device_name,
            "age_ms": round((now - place.read_at).total_seconds() * 1000),
        }
        for place in DevicePlace.objects.filter(user=user, book=book).order_by("-read_at", "-id")
    ]


def _book(user: CustomUser, book_code: str) -> Book | None:
    book = Book.objects.filter(code=book_code).first()
    if book is not None:
        book.ensure_can_be_read_by(user)
    return book


@require_http_methods(["GET"])
@api_login_required
def places(request: HttpRequest, book_code: str) -> JsonResponse:
    user = get_custom_user(request)
    book = _book(user, book_code)
    if book is None:
        return JsonResponse({"error": f"No book {book_code}"}, status=404)
    return JsonResponse(
        {"user": user.id, "book": book.code, "places": _all_places(user, book)},
    )


@csrf_exempt
@require_http_methods(["PUT"])
@api_login_required
def device_place(request: HttpRequest, book_code: str, device: UUID) -> JsonResponse:  # noqa: PLR0911
    # Instead of a CSRF token: another site cannot send this header without a CORS preflight.
    if request.headers.get("X-Lexiflux") != "1":
        return JsonResponse({"error": "The X-Lexiflux header is missing"}, status=403)
    if request.content_type != "application/json":
        return JsonResponse({"error": "The request is not JSON"}, status=415)
    try:
        body = json.loads(request.body)
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        return JsonResponse({"error": "The request is not a JSON object"}, status=400)
    user = get_custom_user(request)
    if body.get("user") != user.id:
        return JsonResponse({"error": "Another reader is signed in"}, status=409)
    book = _book(user, book_code)
    if book is None:
        return JsonResponse({"error": f"No book {book_code}"}, status=404)

    now = timezone.now()
    try:
        fields = _row_fields(body, now)
        known_moves = _known_moves(body.get("known_moves"))
        opened_at = _moment(now, body.get("opened_age_ms"))
    except (TypeError, ValueError) as e:
        return JsonResponse({"error": str(e)}, status=400)

    with transaction.atomic():
        location = ReadingLoc.lock(user, book)
        row = DevicePlace.objects.filter(user=user, book=book, device=device).first()
        if row is None or (fields["seq"] > row.seq and row.move in known_moves):
            row, _ = DevicePlace.objects.update_or_create(
                user=user,
                book=book,
                device=device,
                defaults=fields,
            )
            location.follow_newest_place(opened_at)
        answer = {
            "user": user.id,
            "book": book.code,
            "device": str(device),
            **_stored(row),
            "places": _all_places(user, book),
        }
    return JsonResponse(answer)
