"""The reader's own books: editing, archiving, deleting."""

import json
from typing import Any

from django.db.models import Q
from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_GET, require_http_methods

from lexiflux.auth import api_login_required
from lexiflux.custom_user import get_custom_user
from lexiflux.lexiflux_settings import settings
from lexiflux.models import Author, Book, CustomUser, Language

AUTHOR_SUGGESTION_PAGE_SIZE = 15
TEXT_LIMITS: dict[str, int] = {
    "title": Book._meta.get_field("title").max_length,  # noqa: SLF001
    "author": Author._meta.get_field("name").max_length,  # noqa: SLF001
}


def language_choices() -> list[dict[str, str]]:
    return [
        {"code": language.google_code, "name": language.name}
        for language in Language.objects.order_by("name")
    ]


def find_language(code: Any) -> Language | None:
    return Language.objects.filter(google_code=code).first() if isinstance(code, str) else None


def _can_archive(user: CustomUser, book: Book) -> bool:
    return user.is_superuser or book.owner_id == user.pk


def _can_dispose_of(user: CustomUser, book: Book) -> bool:
    """Whether the user may delete the book or show it to everybody."""
    return book.owner_id is None or _can_archive(user, book)


def _details(user: CustomUser, book: Book) -> dict[str, Any]:
    can_dispose = _can_dispose_of(user, book)
    return {
        "id": book.pk,
        "code": book.code,
        "title": book.title,
        "author": book.author.name,
        "language": book.language_id,
        # Null where the reader has no say in it.
        "public": book.public if can_dispose and not settings.lexiflux.skip_auth else None,
        "archived": book.archived if _can_archive(user, book) else None,
        "can_delete": can_dispose,
        "languages": language_choices(),
    }


@require_http_methods(["GET", "PUT", "DELETE"])
@api_login_required
def book_details(request: HttpRequest, book_id: int) -> JsonResponse:
    user = get_custom_user(request)
    book = Book.objects.select_related("author").filter(pk=book_id).first()
    if book is None:
        return JsonResponse({"error": "There is no such book"}, status=404)
    book.ensure_can_be_read_by(user)
    if request.method == "PUT":
        if response := _update(request, user, book):
            return response
    elif request.method == "DELETE":
        if not _can_dispose_of(user, book):
            return JsonResponse({"error": "Only its owner can delete this book"}, status=403)
        book.delete()
        return JsonResponse({"success": "Book deleted successfully"})
    return JsonResponse(_details(user, book))


def _text_errors(texts: dict[str, str]) -> dict[str, str]:
    errors = {}
    for name, limit in TEXT_LIMITS.items():
        if not texts[name]:
            errors[name] = f"{name.capitalize()} is required"
        elif len(texts[name]) > limit:
            errors[name] = f"At most {limit} characters"
    return errors


def _update(request: HttpRequest, user: CustomUser, book: Book) -> JsonResponse | None:
    """The answer only when something is wrong; nothing is saved then."""
    try:
        data = json.loads(request.body)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return JsonResponse({"error": "The request is not a JSON object"}, status=400)

    texts = {name: str(data.get(name) or "").strip() for name in TEXT_LIMITS}
    errors = _text_errors(texts)
    code = data.get("language")
    language = find_language(code)
    if language is None:
        errors["language"] = "Unknown language" if code else "Language is required"
    flags = {name: data[name] for name in ("public", "archived") if data.get(name) is not None}
    errors |= {
        name: "Must be true or false" for name, flag in flags.items() if not isinstance(flag, bool)
    }
    if errors:
        return JsonResponse({"error": next(iter(errors.values())), "fields": errors}, status=400)

    allowed = _details(user, book)
    for name, flag in flags.items():
        if allowed[name] is not None:
            setattr(book, name, flag)
    book.title = texts["title"]
    # Names are not unique in the database.
    author = Author.objects.filter(name=texts["author"]).first()
    book.author = author or Author.objects.create(name=texts["author"])
    book.language = language
    book.save()
    return None


@require_GET
@api_login_required
def search_authors(request: HttpRequest) -> JsonResponse:
    """Authors with a word that starts with `author`; with several words, those that contain it."""
    query = request.GET.get("author", "").strip()
    found: list[str] = []
    if query:
        condition = Q(name__icontains=query)
        if " " not in query:
            condition = Q(name__istartswith=query)
            for separator in " -.":
                condition |= Q(name__icontains=f"{separator}{query}")
        names = Author.objects.filter(condition).order_by("name").values_list("name", flat=True)
        found = list(names.distinct()[: AUTHOR_SUGGESTION_PAGE_SIZE + 1])
    return JsonResponse(
        {
            "authors": found[:AUTHOR_SUGGESTION_PAGE_SIZE],
            "more": len(found) > AUTHOR_SUGGESTION_PAGE_SIZE,
        },
    )
