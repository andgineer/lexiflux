"""View for searching for a term in a book."""

import logging
import re
from dataclasses import asdict, dataclass
from html import escape

from django.http import HttpRequest, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_POST

from lexiflux.auth import api_login_required
from lexiflux.custom_user import get_custom_user
from lexiflux.models import Book, BookPage, html_to_text, normalize_for_search

logger = logging.getLogger(__name__)

MAX_SEARCH_RESULTS = 20
CONTEXT_WORDS_AROUND_MATCH = 5
MIN_CHARS_TO_SEARCH = 3


@dataclass
class SearchResult:
    """A match with the words around it."""

    page: int
    before: str
    match: str
    after: str


def get_searchable_pages(
    book: Book,
    search_term: str,
    start_page: int,
    limit: int,
) -> list[BookPage]:
    """Get pages that contain the search term, starting from given page number."""
    normalized_term = normalize_for_search(search_term)
    return BookPage.objects.filter(  # type: ignore
        book=book,
        normalized_content__icontains=normalized_term,
        number__gte=start_page,
    ).order_by("number")[:limit]


def find_word_boundary(text: str, pos: int, direction: int) -> int:
    """Find word boundary in given direction (-1 for left, 1 for right)."""
    while 0 <= pos < len(text) and not text[pos].isspace():
        pos += direction
    return max(0, min(pos, len(text) - 1))


def get_context_boundaries(
    content: str,
    word_start: int,
    word_end: int,
    context_words: int = 5,
) -> tuple[int, int]:
    """Get the start and end positions for context around a word."""
    context_start = word_start
    context_end = word_end

    # Get words before
    for _ in range(context_words):
        while context_start > 0 and content[context_start - 1].isspace():
            context_start -= 1
        temp_pos = find_word_boundary(content, context_start - 1, -1)
        if temp_pos <= 0:
            break
        context_start = temp_pos + 1

    # Get words after
    for _ in range(context_words):
        while context_end < len(content) and content[context_end].isspace():
            context_end += 1
        temp_pos = find_word_boundary(content, context_end, 1)
        if temp_pos >= len(content):
            break
        context_end = temp_pos

    return context_start, context_end


def create_highlighted_context(context: str, term_start: int, term_length: int) -> str:
    """Create HTML-safe highlighted context."""
    context = escape(context)
    return (
        f"{context[:term_start]}"
        f'<span class="bg-warning">'
        f"{context[term_start : term_start + term_length]}"
        f"</span>"
        f"{context[term_start + term_length :]}"
    )


def find_matches_in_page(  # pylint: disable=too-many-locals
    page: BookPage,
    search_term: str,
    whole_words: bool,
) -> list[SearchResult]:
    """Find all matches of search_term in the page."""
    results = []
    content = html_to_text(page.content)
    search_term_norm = normalize_for_search(search_term)

    # Split into words on any non-word characters
    words = re.findall(r"\b\w+\b", content)

    i = 0
    while i < len(words):
        word_norm = normalize_for_search(words[i])
        is_match = (
            (word_norm == search_term_norm) if whole_words else (search_term_norm in word_norm)
        )

        if is_match:
            start = max(0, i - CONTEXT_WORDS_AROUND_MATCH)
            end = min(len(words), i + CONTEXT_WORDS_AROUND_MATCH + 1)
            results.append(
                SearchResult(
                    page=page.number,
                    before=" ".join(words[start:i]),
                    match=words[i],
                    after=" ".join(words[i + 1 : end]),
                ),
            )

        i += 1

    return results


@require_POST
@api_login_required
def search(request: HttpRequest) -> JsonResponse:
    """Search for a term in the book."""
    user = get_custom_user(request)
    book_code = request.POST.get("book-code")
    search_term = request.POST.get("searchInput", "").strip()
    whole_words = request.POST.get("whole-words") == "on"
    start_page = int(request.POST.get("start_page", "1"))

    if not book_code:
        raise ValueError("Expected book-code")

    if len(search_term) < MIN_CHARS_TO_SEARCH:
        return JsonResponse({"results": [], "next_page": None})

    book = get_object_or_404(Book, code=book_code)
    book.ensure_can_be_read_by(user)

    pages = get_searchable_pages(book, search_term, start_page, MAX_SEARCH_RESULTS + 1)
    page_list = list(pages)

    results: list[SearchResult] = []
    for page in page_list[:MAX_SEARCH_RESULTS]:
        page_results = find_matches_in_page(page, search_term, whole_words)
        results.extend(page_results)

    next_page = None
    if len(page_list) > MAX_SEARCH_RESULTS:
        next_page = page_list[MAX_SEARCH_RESULTS].number

    return JsonResponse(
        {"results": [asdict(result) for result in results], "next_page": next_page},
    )
