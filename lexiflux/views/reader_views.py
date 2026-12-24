"""Views for the reader page."""

import logging
import os
from html import escape

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST
from lxml import etree
from pagesmith import parse_partial_html

from lexiflux.auth import smart_login_required
from lexiflux.custom_user import get_custom_user
from lexiflux.ebook.book_loader_base import BookLoaderBase, normalize_path
from lexiflux.language.book_chat.book_text import BookText
from lexiflux.models import (
    Book,
    BookImage,
    BookPage,
    Language,
    LanguagePreferences,
    ReaderSettings,
    ReadingLoc,
)
from lexiflux.safe_markup import remove_active_content, to_html

MAX_SEARCH_RESULTS = 10

log = logging.getLogger()


def rewire_epub_references(content: str, book: Book) -> str:
    """Safe markup with image sources / link targets replaced with the Django view URL."""
    root = parse_partial_html(content)
    if root is None:
        return escape(content)

    # First: the links made below would not pass.
    remove_active_content(root)
    rewire_epub_images(root, book)
    rewire_epub_links(root)

    return to_html(root)


def rewire_epub_images(root: etree._Element, book: Book) -> None:
    for img in root.iter("img"):
        original_src = img.get("src")
        if not original_src:
            continue

        new_src = lookup_image_in_database(original_src, book)
        if new_src:
            img.set("src", new_src)


def lookup_image_in_database(original_src, book):
    normalized_src = normalize_path(original_src)

    try:
        # First, try with the full normalized path
        image = BookImage.objects.get(book=book, filename=normalized_src)
    except BookImage.DoesNotExist:
        try:
            # If not found, try with just the filename
            image = BookImage.objects.get(
                book=book,
                filename__endswith=os.path.basename(normalized_src),
            )
        except BookImage.DoesNotExist:
            log.warning(f"Warning: Image not found in database for src: {original_src}")
            return None

    return reverse(
        "serve_book_image",
        kwargs={"book_code": book.code, "image_filename": image.filename},
    )


def rewire_epub_links(root: etree._Element) -> None:
    for link in root.iter("a"):
        href = link.get("href")
        if not href:
            continue

        if href.startswith(("http://", "https://", "ftp://", "mailto:")):
            continue  # Skip external links

        normalized_href = normalize_path(href)
        link.set("href", "javascript:void(0);")
        link.set("data-href", normalized_href)


def render_page(page_db: BookPage) -> str:
    """Render the page using the parsed word."""
    content = page_db.content
    result = []
    last_end = 0

    for word_idx, word_pos in enumerate(page_db.words):
        # Add text between words (if any)
        start, end = word_pos
        if start > last_end:
            result.append(content[last_end:start])

        # Add the word with span
        word = content[start:end]
        result.append(f'<span id="word-{word_idx}" class="word">{word}</span>')
        last_end = end

    # Add any remaining text after the last word
    if last_end < len(content):
        result.append(content[last_end:])
    return rewire_epub_references("".join(result), page_db.book)


@smart_login_required  # type: ignore
def reader(request: HttpRequest) -> HttpResponse:
    """Open the book in reader.

    If the book code not given open the latest book.
    Send jump status to set jump buttons active/inactive.
    """
    user = get_custom_user(request)
    book_code = request.GET.get("book-code")
    page_number = request.GET.get("book-page-number")
    book = Book.objects.filter(code=book_code).first() if book_code else None
    if not book:
        if book_code:
            log.warning(f"Book {book_code} not found")
        reading_location = ReadingLoc.objects.filter(user=user).order_by("-last_access").first()
        if not reading_location:
            return redirect("library")  # Redirect if the user has no reading history

        book = reading_location.book
        book_code = book.code  # Update book_code to be used in the response
        page_number = reading_location.page_number
    book.ensure_can_be_read_by(user)

    if not page_number:
        # if the book-code is provided but book-page-number is not: first page or last read page
        reading_location = ReadingLoc.objects.filter(book=book, user=user).first()
        page_number = reading_location.page_number if reading_location else 1
    else:
        page_number = int(page_number)  # Ensure page_number is an integer

    log.info(f"Opening book {book_code} at page {page_number} for user {user.username}")
    book_page = BookPage.objects.get(book=book, number=page_number)

    language_preferences = LanguagePreferences.get_or_create_language_preferences(
        user,
        book.language,  # type: ignore[arg-type]
    )
    # Minimize user's confusion:
    # we expect when he goes to the Language preferences he wants to change the preferences
    # for the language of the book he just read. Language preferences editor could be very
    # confusing if you do not notice for which language you are changing the preferences.
    if user.default_language_preferences != language_preferences:
        user.default_language_preferences = language_preferences
        user.save()
    lexical_articles = language_preferences.get_lexical_articles()

    reading_location = ReadingLoc.get_or_create_reading_loc(user=user, book=book)

    # update so it will be the last accessed location even if the user won't change the page
    ReadingLoc.update_reading_location(
        user=user,
        book_id=book.id,
        page_number=page_number,
        top_word_id=reading_location.word,
    )

    is_first_jump = reading_location.current_jump <= 0
    is_last_jump = reading_location.current_jump == len(reading_location.jump_history) - 1
    log.info(
        f"Jump status: book {book_code}, is_first_jump {is_first_jump}, "
        f"is_last_jump {is_last_jump}",
    )

    reader_settings = ReaderSettings.get_settings(
        user=user,
        book=book,
    )

    return render(
        request,
        "reader.html",
        {
            "book": book_page.book,
            "page": book_page,
            "lexical_articles": lexical_articles,
            "top_word": reading_location.word,
            "is_first_jump": is_first_jump,
            "is_last_jump": is_last_jump,
            "settings": reader_settings,
            "languages": Language.objects.values("google_code", "name"),
        },
    )


def _text_end_page(book: Book, page_number: int) -> int | None:
    # Book chat's limit when no word is on screen: the nearest earlier page with words.
    end = BookText(book, None).end_before(page_number)
    return None if end is None else end.page


@smart_login_required  # type: ignore
def page(request: HttpRequest) -> HttpResponse:
    """Book page."""
    user = get_custom_user(request)
    book_code = request.GET.get("book-code")
    page_number = request.GET.get("book-page-number")
    if not book_code:
        return HttpResponse("error: Book code is required", status=400)

    book = Book.get_if_can_be_read(user, code=book_code)
    try:
        page_number = int(page_number) if page_number else 1
        if page_number < 1:
            page_number = 1
        elif page_number > book.pages.count():
            page_number = book.pages.count()
        book_page = BookPage.objects.filter(book__code=book_code, number=page_number).first()
        if not book_page:
            raise BookPage.DoesNotExist
    except (BookPage.DoesNotExist, ValueError):
        return HttpResponse(
            f"error: Page {page_number} not found in book '{book_code}'",
            status=500,
        )

    cache_key = f"page_html_{book_code}_{page_number}"
    page_html = cache.get(cache_key)
    if page_html is None:
        log.info(f"Rendering page {page_number} of book {book_code}")
        page_html = render_page(book_page)
        cache.set(cache_key, page_html, timeout=3600)  # Cache for 1 hour

    return JsonResponse(
        {
            "html": page_html,
            "data": {
                "bookCode": book_code,
                "pageNumber": page_number,
                "textEndPage": _text_end_page(book, page_number),
            },
        },
    )


@smart_login_required  # type: ignore
def serve_book_image(request, book_code, image_filename):
    """Serve the book image."""
    user = get_custom_user(request)
    book = Book.get_if_can_be_read(user, code=book_code)

    image = get_object_or_404(BookImage, book=book, filename=image_filename)
    return HttpResponse(
        image.image_data,
        content_type=image.content_type,
        # An SVG opened by itself is a document that can run scripts.
        headers={
            "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
            "X-Content-Type-Options": "nosniff",
        },
    )


@smart_login_required
@require_POST  # type: ignore
def location(request: HttpRequest) -> HttpResponse:
    """Read location changed."""
    user = get_custom_user(request)
    try:
        book_code = request.POST.get("book-code")
        page_number = int(request.POST.get("book-page-number", "0"))
        top_word = int(request.POST.get("top-word", "0"))
        if not book_code:
            raise ValueError("book-code is missing")
    except (TypeError, ValueError, KeyError):
        return HttpResponse("Invalid or missing parameters", status=400)

    log.info(f"Location changed: book {book_code}, page {page_number}, top word {top_word}")
    book = Book.get_if_can_be_read(user, code=book_code)

    ReadingLoc.update_reading_location(
        user=user,
        book_id=book.id,
        page_number=page_number,
        top_word_id=top_word,
    )
    return HttpResponse(status=200)


@smart_login_required
@require_POST  # type: ignore
def jump(request: HttpRequest) -> HttpResponse:
    """Jump to a specific location in the book."""
    user = get_custom_user(request)
    try:
        book_code = request.POST.get("book-code")
        page_number = int(request.POST.get("book-page-number", "0"))
        top_word = int(request.POST.get("top-word", "0"))

        if not book_code:
            return JsonResponse({"error": "Missing book code"}, status=400)

        book = Book.get_if_can_be_read(user, code=book_code)
        reading_loc = ReadingLoc.get_or_create_reading_loc(user=user, book=book)
        reading_loc.jump(page_number, top_word)

        return JsonResponse({"success": True})
    except ValueError:
        return JsonResponse({"error": "Invalid page number or top word"}, status=400)


@smart_login_required
@require_POST  # type: ignore
def jump_back(request: HttpRequest) -> HttpResponse:
    """Jump back to the previous location in the book."""
    user = get_custom_user(request)
    book_code = request.POST.get("book-code")
    if not book_code:
        return JsonResponse({"error": "Missing book code"}, status=400)

    book = Book.get_if_can_be_read(user, code=book_code)
    reading_loc = ReadingLoc.get_or_create_reading_loc(user=user, book=book)

    page_number, word = reading_loc.jump_back()
    return JsonResponse({"success": True, "page_number": page_number, "word": word})


@smart_login_required
@require_POST  # type: ignore
def jump_forward(request: HttpRequest) -> HttpResponse:
    """Jump forward to the next location in the book."""
    user = get_custom_user(request)
    book_code = request.POST.get("book-code")
    if not book_code:
        return JsonResponse({"error": "Missing book code"}, status=400)

    book = Book.get_if_can_be_read(user, code=book_code)
    reading_loc = ReadingLoc.get_or_create_reading_loc(user=user, book=book)

    page_number, word = reading_loc.jump_forward()
    return JsonResponse({"success": True, "page_number": page_number, "word": word})


@smart_login_required  # type: ignore
def get_jump_status(request: HttpRequest) -> HttpResponse:
    """Get the status of the jump history."""
    user = get_custom_user(request)
    book_code = request.GET.get("book-code")
    if not book_code:
        return JsonResponse({"error": "Missing book code"}, status=400)

    book = Book.get_if_can_be_read(user, code=book_code)

    reading_loc = ReadingLoc.get_or_create_reading_loc(user=user, book=book)

    is_first_jump = reading_loc.current_jump <= 0
    is_last_jump = reading_loc.current_jump == len(reading_loc.jump_history) - 1
    log.info(
        f"Jump status: book {book_code}, is_first_jump {is_first_jump}, "
        f"is_last_jump {is_last_jump}",
    )

    return JsonResponse({"is_first_jump": is_first_jump, "is_last_jump": is_last_jump})


def find_closest_word_for_anchor(book_page: BookPage, link: str) -> int:
    """Find the word closest to the anchor in the given link using direct string search."""
    anchor_id = link.split("#", 1)[1] if "#" in link else None
    if not anchor_id:
        return 0

    return BookLoaderBase.find_anchor_word_position(book_page, anchor_id)


def find_closest_word_index(positions: list[tuple[int, int]], target_position: int) -> int:  # noqa: PLR0911
    """Find the index of the word closest to the target position using binary search."""
    if not positions:
        return 0

    left, right = 0, len(positions) - 1

    if target_position <= positions[0][0]:
        return 0
    if target_position >= positions[-1][1]:
        return len(positions) - 1

    while left <= right:
        mid = (left + right) // 2
        mid_start, mid_end = positions[mid]

        # Direct hit - position is within this word
        if mid_start <= target_position <= mid_end:
            return mid

        if mid_start > target_position:
            # Target is before this word
            right = mid - 1
        else:
            # Target is after this word
            left = mid + 1

    # If we didn't find an exact match, determine closest word
    if left >= len(positions):
        return right
    if right < 0:
        return left

    # always prefer word before the target
    return left


@smart_login_required
@require_POST  # type: ignore
def link_click(request: HttpRequest) -> HttpResponse:
    """Handle a link click in the book."""
    user = get_custom_user(request)
    book_code = request.POST.get("book-code")
    link = request.POST.get("link")

    if not link:
        return JsonResponse({"success": False, "error": "No link provided"})

    book = get_object_or_404(Book, code=book_code)

    # Get the page number from the anchor_map
    page_info = book.anchor_map.get(link)
    log.info(f"Link clicked: {link}, page_info: {page_info}")

    if not page_info:
        return JsonResponse({"success": False, "error": f"Link {link} not found in anchor map"})

    new_page_number = page_info["page"]

    book_page = get_object_or_404(BookPage, book=book, number=new_page_number)
    new_word = find_closest_word_for_anchor(book_page, link)

    # Get or create the reading location for this user and book
    reading_loc = ReadingLoc.get_or_create_reading_loc(user, book)

    # Use the jump method to update the reading location and jump history
    reading_loc.jump(new_page_number, new_word)

    return JsonResponse({"success": True, "page_number": new_page_number, "word": new_word})


def get_reader_settings_fields() -> list[str]:
    """Get all fields from ReaderSettings model except user and book."""
    return [
        field.name
        for field in ReaderSettings._meta.get_fields()  # noqa: SLF001
        if field.name not in ["id", "user", "book"]
    ]


@smart_login_required  # type: ignore
def load_reader_settings(request: HttpRequest) -> HttpResponse:  # pragma: no cover
    """Load reader settings for a user and specific book.

    Obsolete - we load reader settings as part of the reader view.

    Query Parameters:
        book_code (required): The unique code of the book

    Returns:
        JsonResponse containing reader settings including:
        - font_size
        - font_family
        - other future settings

    """
    user = get_custom_user(request)
    try:
        book_code = request.GET.get("book_code")
        if not book_code:
            return JsonResponse({"error": "Book code is required"}, status=400)

        book = Book.objects.get(code=book_code)
        settings_dict = ReaderSettings.get_settings(user=user, book=book)

        return JsonResponse(settings_dict)

    except Book.DoesNotExist:
        return JsonResponse({"error": "Book not found"}, status=404)
    except Exception as e:  # noqa: BLE001
        log.error(f"Error loading reader settings: {str(e)}")
        return JsonResponse({"error": "Failed to load settings"}, status=500)


@smart_login_required
@require_POST  # type: ignore
def save_reader_settings(request: HttpRequest) -> HttpResponse:
    """Save reader settings for a user and specific book.

    POST Parameters:
        book_code (required): The unique code of the book
        Any field from ReaderSettings model can be provided

    Returns:
        HttpResponse with appropriate status code

    """
    user = get_custom_user(request)
    try:
        book_code = request.POST.get("book_code")
        if not book_code:
            return JsonResponse({"error": "Book code is required"}, status=400)

        book = Book.objects.get(code=book_code)

        # Pass all provided settings to the model
        settings = dict(request.POST.items())
        settings.pop("book_code")  # Remove book_code from settings dict

        if not settings:
            return JsonResponse({"error": "No settings provided"}, status=400)

        ReaderSettings.save_settings(user=user, reader_settings=settings, book=book)

        return HttpResponse(status=200)

    except Book.DoesNotExist:
        return JsonResponse({"error": "Book not found"}, status=404)
    except ValidationError as e:
        log.error(f"Validation error saving reader settings: {str(e)}")
        return JsonResponse({"error": str(e)}, status=400)
    except Exception as e:  # noqa: BLE001
        log.error(f"Error saving reader settings: {str(e)}")
        return JsonResponse({"error": "Failed to save settings"}, status=500)
