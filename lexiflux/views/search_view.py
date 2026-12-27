"""View for searching for a term in a book."""

import logging
import re
from dataclasses import asdict, dataclass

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
