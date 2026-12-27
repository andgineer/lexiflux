"""The built Vue app and the data it takes to the device."""

from datetime import datetime
from pathlib import Path
from typing import Any

from django.conf import settings as django_settings
from django.db.models import Count, Max, Q
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.utils import timezone
from django.utils.cache import get_conditional_response
from django.views.decorators.http import require_GET

from lexiflux.__about__ import __version__
from lexiflux.auth import api_login_required
from lexiflux.custom_user import get_custom_user
from lexiflux.language.book_chat.book_text import BookText, WordPos
from lexiflux.lexiflux_settings import settings
from lexiflux.models import (
    Book,
    BookPage,
    CustomUser,
    DevicePlace,
    Language,
    LanguagePreferences,
    ReaderSettings,
    ReadingLoc,
)
from lexiflux.views.reader_views import find_closest_word_for_anchor, render_page

# Raise it when render_page or the splitting into words changes: devices then fetch the texts anew.
RENDERER_VERSION = 2

NOT_BUILT = "The app is not built. Run `invoke buildjs`, in Docker `./manage update`."


def _built_file(name: str, content_type: str) -> HttpResponse:
    try:
        content = (Path(django_settings.WEBAPP_DIR) / name).read_bytes()
    except FileNotFoundError:
        return HttpResponse(NOT_BUILT, content_type="text/plain", status=503)
    # The browser asks every time, so a new version is seen at once.
    return HttpResponse(content, content_type=content_type, headers={"Cache-Control": "no-cache"})


@require_GET
def app(request: HttpRequest, **_in_the_address: Any) -> HttpResponse:  # noqa: ARG001
    return _built_file("index.html", "text/html; charset=utf-8")


@require_GET
def service_worker(request: HttpRequest) -> HttpResponse:  # noqa: ARG001
    return _built_file("sw.js", "text/javascript; charset=utf-8")


def _visible_books(user: CustomUser) -> list[Book]:
    books = Book.objects.select_related("author", "language").defer("anchor_map")
    if not user.is_superuser:
        books = books.filter(Q(owner=user) | Q(shared_with=user) | Q(public=True)).distinct()
    return list(books)


def _text_version(book: Book) -> str:
    return f"{RENDERER_VERSION}-{book.current_text_hash()}"


def _language_settings(user: CustomUser, language: Language) -> dict[str, Any]:
    preferences = LanguagePreferences.get_or_create_language_preferences(user, language)
    return {
        "name": language.name,
        "user_language": preferences.user_language_id,
        "translator": preferences.inline_translation,
        "translator_version": preferences.inline_version,
        "articles": [
            {
                "id": article.id,
                "type": article.type,
                "title": article.title,
                "parameters": article.parameters,
                "version": article.version,
                "keeps_line_breaks": article.keeps_line_breaks,
                "takes_follow_ups": article.takes_follow_ups,
            }
            for article in preferences.get_lexical_articles()
        ],
    }


def _reader_settings(user: CustomUser) -> dict[str, Any]:
    saved = ReaderSettings.objects.filter(user=user).select_related("book")
    by_book = {
        row.book.code if row.book else "": {
            "font_family": row.font_family,
            "font_size": row.font_size,
        }
        for row in saved
    }
    latest = next(iter(by_book.values()), {"font_family": None, "font_size": None})
    return {"default": latest, "books": {code: row for code, row in by_book.items() if code}}


@require_GET
@api_login_required
def boot(request: HttpRequest) -> JsonResponse:
    user = get_custom_user(request)
    # The app compares this cookie, new after every login, with the one its saved data came with.
    get_token(request)
    languages = Language.objects.filter(
        pk__in={book.language_id for book in _visible_books(user) if book.language_id},
    )
    return JsonResponse(
        {
            "user": user.id,
            "user_name": user.username,
            "user_language": user.language_id,
            "single_user": settings.lexiflux.skip_auth,
            "version": __version__,
            "reader_settings": _reader_settings(user),
            "languages": {
                language.google_code: _language_settings(user, language) for language in languages
            },
        },
    )


def _age_ms(now: datetime, moment: datetime) -> int:
    return max(round((now - moment).total_seconds() * 1000), 0)


@require_GET
@api_login_required
def library(request: HttpRequest) -> JsonResponse:
    user = get_custom_user(request)
    books = _visible_books(user)
    now = timezone.now()
    page_counts = dict(
        BookPage.objects.filter(book__in=books)
        .order_by()
        .values_list("book")
        .annotate(Count("id")),
    )
    locations = {
        location.book_id: location
        for location in ReadingLoc.objects.filter(user=user, last_access__isnull=False)
    }
    places_read_at = dict(
        DevicePlace.objects.filter(user=user).values_list("book").annotate(Max("read_at")),
    )

    def place(book: Book) -> dict[str, Any] | None:
        location = locations.get(book.id)
        if location is None:
            return None
        position = WordPos(location.page_number, location.word)
        return {
            "page": location.page_number,
            "word": location.word,
            "chapter": BookText(book, position).chapter(position),
            "read_age_ms": _age_ms(now, places_read_at.get(book.id) or location.last_access),
            "opened_age_ms": _age_ms(now, location.last_access),
        }

    return JsonResponse(
        {
            "user": user.id,
            "books": [
                {
                    "id": book.id,
                    "code": book.code,
                    "title": book.title,
                    "author": book.author.name,
                    "language": book.language and book.language.google_code,
                    "language_name": book.language and book.language.name,
                    # Archiving hides a book only from its owner.
                    "archived": book.archived and book.owner_id == user.id,
                    "pages": page_counts.get(book.id, 0),
                    "place": place(book),
                    "text_version": _text_version(book),
                }
                for book in books
            ],
        },
    )


def _contents(book: Book) -> list[dict[str, Any]]:
    return [{"title": title, "page": page, "word": word} for title, page, word in book.toc or []]


def _link_targets(book: Book) -> dict[str, dict[str, int]]:
    numbers = {target["page"] for target in book.anchor_map.values()}
    pages = {page.number: page for page in book.pages.filter(number__in=numbers)}
    return {
        link: {
            "page": target["page"],
            "word": find_closest_word_for_anchor(pages[target["page"]], link),
        }
        for link, target in book.anchor_map.items()
        if target["page"] in pages
    }


def _pages(book: Book, first: int, count: int | None) -> list[dict[str, Any]]:
    before = BookText(book, None).end_before(first)
    text_end_page = before and before.page
    pages = book.pages.filter(number__gte=first).order_by("number")
    if count is not None:
        pages = pages.filter(number__lt=first + count)
    result = []
    for page in pages:
        page.book = book
        result.append(
            {
                "number": page.number,
                "html": render_page(page),
                "text_end_page": text_end_page,
            },
        )
        if page.words:
            text_end_page = page.number
    return result


@require_GET
@api_login_required
def book_text(request: HttpRequest, book_code: str) -> HttpResponse:
    """The whole text, or `count` pages from page `from`, so that a cut download can go on."""
    book = Book.objects.filter(code=book_code).first()
    if book is None:
        return JsonResponse({"error": f"No book {book_code}"}, status=404)
    book.ensure_can_be_read_by(get_custom_user(request))
    try:
        first = int(request.GET.get("from", 1))
        count = int(request.GET["count"]) if "count" in request.GET else None
    except ValueError:
        return JsonResponse({"error": "`from` and `count` are page numbers"}, status=400)

    version = _text_version(book)
    etag = f'"{version}"'
    response = get_conditional_response(request, etag=etag)
    if response is None:
        pages = _pages(book, first, count)
        last = pages[-1]["number"] if pages else first
        following = book.pages.filter(number__gt=last).order_by("number").first()
        text = {
            "book": book.code,
            "version": version,
            "page_count": book.pages.count(),
            "pages": pages,
            "next_page": following and following.number,
        }
        if first <= 1:
            text |= {
                "title": book.title,
                "contents": _contents(book),
                "links": _link_targets(book),
            }
        response = JsonResponse(text)
    response["ETag"] = etag
    response["Cache-Control"] = "private, no-cache"
    return response
