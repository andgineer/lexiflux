import math
from collections.abc import Callable
from dataclasses import dataclass, field
from html import escape, unescape
from typing import Any

import numpy as np
from django.db.models import TextField, Value
from django.db.models.functions import Replace
from pydantic import ValidationError

from lexiflux.language.book_chat import calibre, discovery, other_books, wikipedia
from lexiflux.language.book_chat.book_text import UNSPACED_SCRIPT, BookText, WordPos
from lexiflux.language.book_chat.evidence import (
    HIT_PREFIX,
    CalibreOffer,
    Evidence,
    Hit,
    PassageRead,
    ToolResult,
    WikipediaRead,
)
from lexiflux.language.book_chat.meaning import index as meaning_index
from lexiflux.language.book_chat.meaning.index import MeaningIndex, load_index
from lexiflux.language.book_chat.meaning.runtime import QUERY_PREFIX
from lexiflux.language.word_extractor import parse_words
from lexiflux.models import Book, BookPage, html_to_text, normalize_for_search

CATALOG_PAGE_SIZE = 25
MAX_HITS = 8
HIT_CONTEXT_WORDS = 15
READ_PASSAGE_WORDS = 250
MAX_TOOL_RESULT_CHARS = 6_000
MAX_MEANING_QUERY_CHARS = 300
MAX_MEANING_HITS = 5
MEANING_HIT_CHARS = 1_000
MEANING_QUERY_SECONDS = 20.0
MAX_WIKIPEDIA_QUERY_CHARS = 100
MAX_WIKIPEDIA_SEARCHES = 2
NO_MORE_WIKIPEDIA = "Not run: two Wikipedia searches per question; answer with what you have."
WIKIPEDIA_TOO_LONG = (
    f"Not run: a Wikipedia search is at most {MAX_WIKIPEDIA_QUERY_CHARS} characters."
)
EDITION_OPTION = "edition"
BOOK_PREFIX = "B"
BOOK_OPTION = "book"
INVISIBLE_MARKS = frozenset("\u00ad\u200b\u200c\u200d\u2060\ufeff")


class ToolArgumentError(ValueError):
    pass


@dataclass
class ToolContext:
    text: BookText
    evidence: Evidence
    # Seconds left of the question.
    remaining: Callable[[], float] = lambda: math.inf
    # Loaded at the question's first meaning search.
    index: MeaningIndex | None = field(default=None, repr=False)
    # Wikipedia editions the model may search; empty when Search Wikipedia is off.
    editions: tuple[str, ...] = ()
    wikipedia_searches: int = 0
    spoilers: bool = False
    user: Any = field(default=None, repr=False)
    # Meaning search runs on this platform, so other books can be searched by meaning.
    meaning_supported: bool = False
    # Other books the find tool returned in this question, by ID.
    books: dict[str, BookText] = field(default_factory=dict, repr=False)
    calibre_books: dict[str, CalibreOffer] = field(default_factory=dict)
    other_indexes: dict[str, MeaningIndex] = field(default_factory=dict, repr=False)

    def text_of(self, book: str | None) -> BookText:
        return self.text if book is None else self.books[book]

    def commit(self, result: ToolResult) -> None:
        self.evidence.commit(result)
        for offer in result.offers + result.catalog:
            self.calibre_books[offer.search_id] = offer
        for book_id, book in result.books:
            if book_id not in self.books:
                text = BookText(book, None)
                text.limit = text.last_word()
                self.books[book_id] = text

    def known_book(self, book: Book) -> str | None:
        for book_id, text in self.books.items():
            if text.book.pk == book.pk:
                return book_id
        return None


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    progress: str
    argument: str
    run: Callable[..., ToolResult]
    # Optional string arguments, passed to `run` by name.
    options: tuple[str, ...] = ()
    # The progress line when the call names another book.
    progress_in_book: str | None = None
    # The reply to a call refused before it runs; such a call shows no progress line.
    not_run: Callable[[ToolContext, str, dict[str, str]], str | None] = (
        lambda _ctx, _value, _options: None
    )
    # The parameters when they depend on the question.
    parameters_for: Callable[[ToolContext], dict[str, Any]] | None = None
    # The progress line with spoilers off, when the argument itself could give the ending away.
    progress_spoilers_off: str | None = None

    def spec(self, ctx: ToolContext | None = None) -> dict[str, Any]:
        parameters = self.parameters
        if self.parameters_for is not None and ctx is not None:
            parameters = self.parameters_for(ctx)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": parameters,
            },
        }

    def parse(self, args: dict[str, Any]) -> str:
        """The tool's one argument; anything else the model sends is ignored."""
        value = args.get(self.argument)
        if self.argument not in self.parameters.get("required", []) and not value:
            return ""
        if not isinstance(value, str) or not value.strip():
            raise ToolArgumentError(f"`{self.argument}` must be a non-empty string")
        return " ".join(value.split())

    def parse_options(self, args: dict[str, Any]) -> dict[str, str]:
        options = {
            name: " ".join(args[name].split())
            for name in self.options
            if isinstance(args.get(name), str) and args[name].strip()
        }

        for name in ("page", "edits"):
            if name in self.options and type(args.get(name)) is int:
                options[name] = str(args[name])
        return options

    def progress_line(self, ctx: ToolContext, value: str, options: dict[str, str]) -> str:
        book = options.get(BOOK_OPTION)
        if book is not None and self.progress_in_book is not None:
            return self.progress_in_book.format(title=ctx.books[book].book.title, value=value)
        if not ctx.spoilers and self.progress_spoilers_off is not None:
            return self.progress_spoilers_off
        return self.progress.format(value or options.get("author") or "all books", **options)


def _lang_code(text: BookText) -> str:
    language = text.book.language
    return language.google_code if language else "en"


def _unspaced(query: str) -> bool:
    return UNSPACED_SCRIPT.search(query) is not None


@dataclass(frozen=True)
class SearchWord:
    text: str
    first: int
    last: int
    plain: str


def _joined_by_marks(gap: str) -> bool:
    gap = unescape(gap)
    return bool(gap) and all(char in INVISIBLE_MARKS for char in gap)


def search_words(
    html: str,
    slices: list[tuple[int, int]],
    unspaced: bool = False,
) -> list[SearchWord]:
    words: list[SearchWord] = []
    for index, (start, end) in enumerate(slices):
        piece = html[start:end]
        text = normalize_for_search(piece).strip()
        plain = html_to_text(piece).casefold() if unspaced else ""
        if words and _joined_by_marks(html[slices[index - 1][1] : start]):
            last = words[-1]
            words[-1] = SearchWord(last.text + text, last.first, index, last.plain + plain)
        else:
            words.append(SearchWord(text, index, index, plain))
    return words


def query_words(query: str, lang_code: str) -> list[SearchWord]:
    if _unspaced(query):
        inside = "".join(query.split())
        return [SearchWord(normalize_for_search(inside), 0, 0, inside.casefold())]
    html = escape(query)
    slices, _ = parse_words(html, lang_code=lang_code)
    return [word for word in search_words(html, slices) if word.text]


def _page_runs(
    text: BookText,
    page: BookPage,
    query: list[SearchWord],
    unspaced: bool,
) -> list[tuple[WordPos, WordPos]]:
    words = search_words(
        page.content,
        page.words[: text.permitted_words(page.number)],
        unspaced,
    )
    if unspaced:
        return [
            (WordPos(page.number, word.first), WordPos(page.number, word.last))
            for word in words
            if query[0].plain in word.plain
        ]
    size = len(query)
    texts = [word.text for word in query]
    return [
        (
            WordPos(page.number, words[first].first),
            WordPos(page.number, words[first + size - 1].last),
        )
        for first in range(len(words) - size + 1)
        if [word.text for word in words[first : first + size]] == texts
    ]


def _hit_where(hit: Hit) -> str:
    where = f"{hit.id} ("
    if hit.title is not None:
        where += f"“{hit.title}”, "
    where += f"page {hit.first.page}, word {hit.first.word}"
    if hit.chapter:
        where += f', chapter "{hit.chapter}"'
    return f"{where})"


def _hit_line(hit: Hit) -> str:
    return f"{_hit_where(hit)}: {hit.context}"


def _new_hits(
    ctx: ToolContext,
    ranges: list[tuple[WordPos, WordPos]],
    context: Callable[[WordPos, WordPos], str],
    book: str | None = None,
) -> list[Hit]:
    text = ctx.text_of(book)
    title = None if book is None else text.book.title
    hits = []
    new = 0
    for first, last in ranges:
        hit_id = ctx.evidence.known_id(first, last, book)
        if hit_id is None:
            new += 1
            hit_id = f"{HIT_PREFIX}{len(ctx.evidence.hits) + new}"
        hits.append(
            Hit(hit_id, first, last, text.chapter(first), context(first, last), book, title),
        )
    return hits


def _listed(header: Callable[[int], str], hits: list[Hit]) -> ToolResult | None:
    """The header and as many hits as fit, dropped from the end; None if not even one fits."""
    while hits:
        result = header(len(hits)) + "\n\n" + "\n\n".join(_hit_line(hit) for hit in hits)
        if len(result) <= MAX_TOOL_RESULT_CHARS:
            return ToolResult(result, tuple(PassageRead("hit", hit) for hit in hits))
        hits.pop()
    return None


def _nothing_to_search(ctx: ToolContext, book: str | None) -> str:
    if book is None:
        return "The reader has not reached any text of the book yet: nothing to search."
    return f"“{ctx.books[book].book.title}” has no text to search."


def find_text(ctx: ToolContext, query: str, book: str | None = None) -> ToolResult:
    text = ctx.text_of(book)
    words = query_words(query, _lang_code(text))
    if not words:
        return ToolResult(f'"{query}" has no words to search for.')
    if text.limit is None:
        return ToolResult(_nothing_to_search(ctx, book))
    # A zero-width space is a space in the normalized page text, so spaces are ignored here.
    pages = (
        BookPage.objects.filter(book=text.book, number__lte=text.limit.page)
        .annotate(
            squeezed=Replace(
                "normalized_content",
                Value(" "),
                Value(""),
                output_field=TextField(),
            ),
        )
        .filter(squeezed__icontains=max((w.text for w in words), key=len).replace(" ", ""))
        .order_by("number")
    )
    runs: list[tuple[WordPos, WordPos]] = []
    for page in pages:
        text.cache(page)
        runs.extend(_page_runs(text, page, words, _unspaced(query)))
    if not runs:
        if book is not None:
            return ToolResult(f'No match for "{query}" in “{text.book.title}”.')
        return ToolResult(f'No match for "{query}" in the text the reader may see.')
    total = len(runs)
    if total > MAX_HITS:
        half = MAX_HITS // 2
        runs = runs[:half] + runs[-half:]
    hits = _new_hits(
        ctx,
        runs,
        lambda first, last: text.text(
            text.step_back(first, HIT_CONTEXT_WORDS),
            text.step_forward(last, HIT_CONTEXT_WORDS),
        ),
        book,
    )
    where = "" if book is None else f" in “{text.book.title}”"
    listed = _listed(lambda count: f'{total} hit(s) for "{query}"{where}; {count} listed:', hits)
    if listed is not None:
        return listed
    return ToolResult(
        f'{total} hit(s) for "{query}"{where}; 0 listed: the first hit alone is too long to list.',
    )


def _cut_at_word_end(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if not text[limit].isspace() and " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip()


class _NotSearchedError(Exception):
    pass


def _other_index(ctx: ToolContext, book: str) -> MeaningIndex:
    if book not in ctx.other_indexes:
        other = ctx.books[book].book
        loaded = load_index(other) if meaning_index.ready(other) else None
        if loaded is None and meaning_index.BUILDER.status(other)["state"] == meaning_index.FAILED:
            raise _NotSearchedError(f"Meaning search is not available for “{other.title}”.")
        if loaded is None:
            meaning_index.BUILDER.request(other)
            raise _NotSearchedError(
                f"Meaning search for “{other.title}” is being prepared: use find_text for it.",
            )
        ctx.other_indexes[book] = loaded
    return ctx.other_indexes[book]


def _rows_before_limit(
    ctx: ToolContext,
    book: str | None = None,
) -> tuple[MeaningIndex, list[int]]:
    if book is not None:
        index = _other_index(ctx, book)
    else:
        if ctx.index is None:
            ctx.index = load_index(ctx.text.book)
        if ctx.index is None:
            raise _NotSearchedError("Meaning search is not available for this book.")
        index = ctx.index
    limit = ctx.text_of(book).limit
    rows = (
        []
        if limit is None
        else [row for row, (_first, last) in enumerate(index.chunks) if last <= limit]
    )
    if not rows:
        raise _NotSearchedError(_nothing_to_search(ctx, book))
    return index, rows


def _query_vector(ctx: ToolContext, query: str) -> np.ndarray:
    seconds = min(MEANING_QUERY_SECONDS, ctx.remaining())
    try:
        if seconds <= 0:
            raise TimeoutError
        return meaning_index.embedder_factory().embed([QUERY_PREFIX + query], seconds)[0]
    except TimeoutError as exc:
        raise _NotSearchedError("Meaning search timed out. Use find_text instead.") from exc
    except Exception as exc:
        raise _NotSearchedError(f"Meaning search failed ({exc}). Use find_text instead.") from exc


def _closest(
    index: MeaningIndex,
    rows: list[int],
    vector: np.ndarray,
) -> list[tuple[WordPos, WordPos]]:
    scores = index.vectors[rows] @ vector
    ranges: list[tuple[WordPos, WordPos]] = []
    for position in np.argsort(-scores, kind="stable"):
        first, last = index.chunks[rows[position]]
        if any(first <= other_last and other_first <= last for other_first, other_last in ranges):
            continue
        ranges.append((first, last))
        if len(ranges) == MAX_MEANING_HITS:
            break
    return ranges


def search_book(ctx: ToolContext, query: str, book: str | None = None) -> ToolResult:
    if len(query) > MAX_MEANING_QUERY_CHARS:
        return ToolResult(
            f"Not searched: a meaning search is at most {MAX_MEANING_QUERY_CHARS} characters.",
        )
    try:
        index, rows = _rows_before_limit(ctx, book)
        ranges = _closest(index, rows, _query_vector(ctx, query))
    except _NotSearchedError as exc:
        return ToolResult(str(exc))
    text = ctx.text_of(book)
    hits = _new_hits(
        ctx,
        ranges,
        lambda first, last: _cut_at_word_end(text.text(first, last), MEANING_HIT_CHARS),
        book,
    )
    where = "" if book is None else f" in “{text.book.title}”"
    listed = _listed(
        lambda count: (
            f'The {count} passage(s){where} closest in meaning to "{query}", closest first.'
            " These are the closest passages by meaning and may be unrelated to the question:"
        ),
        hits,
    )
    if listed is not None:
        return listed
    return ToolResult(
        f'Passages closest in meaning to "{query}": the first alone is too long to list.',
    )


def read_passage(ctx: ToolContext, hit_id: str) -> ToolResult:
    hit = ctx.evidence.hits.get(hit_id)
    if hit is None:
        return ToolResult(
            f"{hit_id} was not returned in this question: use an ID that a search gave you.",
        )
    text = ctx.text_of(hit.book)
    words = READ_PASSAGE_WORDS
    while words > 0:
        start = text.step_back(hit.first, words)
        end = text.step_forward(hit.last, words)
        result = f"Passage around {_hit_where(hit)}:\n{text.text(start, end)}"
        if len(result) <= MAX_TOOL_RESULT_CHARS:
            return ToolResult(result, (PassageRead("passage", hit),))
        words = words * 3 // 4
    return ToolResult(f"The passage around {hit.id} is too long to read.")


def _article_line(article: wikipedia.Article) -> str:
    return f"{article.title}\n{article.url}\n{article.text}".rstrip()


def search_wikipedia(ctx: ToolContext, query: str, edition: str = wikipedia.ENGLISH) -> ToolResult:
    where = f'Wikipedia ({edition}) search for "{query}"'
    seconds = min(wikipedia.SEARCH_SECONDS, ctx.remaining())
    if seconds <= 0:
        return ToolResult(f"{where}: {wikipedia.TIMED_OUT}.")
    ctx.wikipedia_searches += 1
    try:
        articles = wikipedia.search(edition, query, seconds)
    except wikipedia.WikipediaError as exc:
        return ToolResult(f"{where}: {exc.reason}.")
    while articles:
        text = f'{len(articles)} Wikipedia ({edition}) article(s) for "{query}":\n\n' + (
            "\n\n".join(_article_line(article) for article in articles)
        )
        if len(text) <= MAX_TOOL_RESULT_CHARS:
            return ToolResult(
                text,
                tuple(WikipediaRead(a.edition, a.title, a.url, a.text) for a in articles),
            )
        articles.pop()
    return ToolResult(f"{where}: the first article alone is too long to list.")


def _wikipedia_refused(ctx: ToolContext, query: str, options: dict[str, str]) -> str | None:
    if ctx.wikipedia_searches >= MAX_WIKIPEDIA_SEARCHES:
        return NO_MORE_WIKIPEDIA
    if len(query) > MAX_WIKIPEDIA_QUERY_CHARS:
        return WIKIPEDIA_TOO_LONG
    if options.get(EDITION_OPTION) not in ctx.editions:
        return f"Not run: `edition` must be one of {', '.join(ctx.editions)}."
    return None


def find_book(ctx: ToolContext, title: str, author: str | None = None, **search: str) -> ToolResult:
    if search:
        return recommend_books(
            ctx,
            search.pop("query", f"{title} {author or ''}".strip()),
            **search,
        )
    if not title and not author:
        return ToolResult("Give a title or author to find_book.")
    matches = other_books.find_books(ctx.user, ctx.text.book, title, author)
    wanted = " ".join(filter(None, [title, author]))
    if not matches:
        return ToolResult(f"No other book matching {wanted}. Try fewer words or another spelling.")
    return _book_results(ctx, matches, f"Books matching {wanted}:")


def _book_results(
    ctx: ToolContext,
    matches: list[other_books.BookMatch],
    heading: str,
    *,
    browsing: bool = False,
    notes: dict[int, str] | None = None,
) -> ToolResult:
    lines = []
    books: list[tuple[str, Book]] = []
    offers = []
    new = 0
    for match in matches:
        name = f"“{match.title[:150]}”"
        if match.author:
            name += f" by {match.author[:100]}"
        if match.book is not None:
            book_id = ctx.known_book(match.book)
            if book_id is None:
                new += 1
                book_id = f"{BOOK_PREFIX}{len(ctx.books) + new}"
            books.append((book_id, match.book))
            lines.append(f"{book_id}: {name}, in the reader's lexiflux library.")
        else:
            offer = CalibreOffer(match.calibre_id or 0, match.title, match.author)
            offers.append(offer)
            source = "" if browsing else " is in the reader's Calibre library."
            lines.append(f"{offer.search_id}: {name}{source}")
        if notes and match.calibre_id:
            lines.append(notes[match.calibre_id])
    lines.append("Search a match with find_text using its ID as book.")
    if offers:
        lines.append(
            f'Example: find_text(book="{offers[0].search_id}", text="...").'
            " The first search imports a private archived copy automatically.",
        )
    return ToolResult(
        "\n".join([heading, *lines]),
        offers=() if browsing else tuple(offers),
        catalog=tuple(offers) if browsing else (),
        books=tuple(books),
    )


_BOOK_PARAMETER = {
    "type": "string",
    "description": (
        "Optional: use a library result ID such as B1 or C9 to search that book"
        " instead of the book the reader is reading."
    ),
}

_DISCOVERY_OPTIONS = ("query", "terms", "language", "vocabulary", "edits", "source")


def _find_book_parameters(ctx: ToolContext) -> dict[str, Any]:  # noqa: ARG001
    properties = FIND_BOOK.parameters["properties"].copy()
    if not calibre.available():
        properties.pop("source")
    return {"type": "object", "properties": properties}


FIND_BOOK = Tool(
    name="find_book",
    description=(
        "Find another book by title, author or both across connected libraries."
        " Use it when the question names another book, author or series."
        " Returns a searchable ID for each match. For hybrid discovery use query for plots,"
        " terms for required forms (alternatives separated by |), vocabulary to check spellings."
        " Frequencies indicate book-level co-occurrence only. Similarity never proves a name."
    ),
    parameters={
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Words of the book's title."},
            "author": {"type": "string", "description": "Optional: words of the author's name."},
            **{
                key: discovery.Search.model_json_schema()["properties"][key]
                for key in _DISCOVERY_OPTIONS
            },
        },
    },
    progress="Looking for “{}” in your books…",
    argument="title",
    options=("author", *_DISCOVERY_OPTIONS),
    parameters_for=_find_book_parameters,
    run=find_book,
)


def search_calibre(
    ctx: ToolContext,
    title: str = "",
    author: str | None = None,
    page: str = "1",
) -> ToolResult:
    try:
        number = int(page)
    except ValueError:
        return ToolResult("Use a page number starting at 1.")
    matches = other_books.find_books(ctx.user, ctx.text.book, title, author, calibre_only=True)
    if not matches:
        return ToolResult(
            "No other Calibre books matched. Try a surname alone, another language,"
            " or no filters to browse.",
        )
    pages = math.ceil(len(matches) / CATALOG_PAGE_SIZE)
    if not 1 <= number <= pages:
        return ToolResult(f"Choose a Calibre page from 1 to {pages}.")
    start = (number - 1) * CATALOG_PAGE_SIZE
    return _book_results(
        ctx,
        matches[start : start + CATALOG_PAGE_SIZE],
        f"Calibre: {len(matches)} other matching books, page {number} of {pages}, by title.",
        browsing=not (title or author) or len(matches) > other_books.MAX_MATCHES,
    )


def recommend_books(ctx: ToolContext, query: str, **options: str) -> ToolResult:
    if len(query) > MAX_MEANING_QUERY_CHARS:
        return ToolResult("Use up to 300 characters describing the plot or themes.")
    try:
        request = discovery.Search.model_validate({"query": query, **options})
    except ValidationError:
        return ToolResult("Check search arguments.")
    items, coverage = discovery.discover(
        ctx.user,
        request,
        exclude=ctx.text.book.pk,
        timeout=ctx.remaining(),
    )
    matches = []
    notes = {}
    for item in items:
        key = item.record.id if item.record else None
        source = other_books.LEXIFLUX if item.book else other_books.CALIBRE
        matches.append(other_books.BookMatch(source, item.title, item.author, item.book, key))
        if key:
            notes[key] = item.evidence[:200]
        elif item.counts:
            coverage.append(f"{item.title[:100]}: {item.evidence[:200]}")
    heading = "\n".join(coverage)
    if not matches:
        return ToolResult(heading + " No other verified matches.")
    result = _book_results(ctx, matches, heading, browsing=True, notes=notes)
    if len(result.text) > MAX_TOOL_RESULT_CHARS:
        return ToolResult("Too many matches. Narrow the query.")
    return result


RECOMMEND_BOOKS = Tool(
    name="recommend_books",
    description=(
        "Find books in the reader's connected libraries by plot, themes, mood or subject."
        " Describe the story or ideas in natural language, not just a title."
        " Returns ranked books and searchable IDs. No import is needed for recommendations."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Themes or plot, up to 300 characters."},
        },
        "required": ["query"],
    },
    progress="Finding similar books…",
    argument="query",
    run=recommend_books,
)


SEARCH_CALIBRE = Tool(
    name="search_calibre",
    description=(
        "Search the connected Calibre catalog, including books never imported into lexiflux."
        " Give part of a title, part of an author name, both, or neither to browse by title."
        " Use the returned book ID with find_text to read a match."
    ),
    parameters={
        "type": "object",
        "properties": {
            "title": FIND_BOOK.parameters["properties"]["title"],
            "author": FIND_BOOK.parameters["properties"]["author"],
            "page": {"type": "integer", "minimum": 1, "description": "Catalog page, default 1."},
        },
    },
    progress="Looking for “{}” in Calibre…",
    argument="title",
    options=("author", "page"),
    run=search_calibre,
)

FIND_TEXT = Tool(
    name="find_text",
    description=(
        "Find a word, name or exact phrase in the part of the book the reader may see. Words"
        " are compared whole, ignoring case and accents; Chinese, Japanese or Thai text is"
        " also found inside longer runs of characters. Returns each hit with its ID, page,"
        " chapter and surrounding text."
    ),
    parameters={
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "Whole words as written in the book, in the book's language.",
            },
            BOOK_OPTION: _BOOK_PARAMETER,
        },
        "required": ["text"],
    },
    progress='Searching the book for "{}"…',
    progress_in_book='Searching “{title}” for "{value}"…',
    argument="text",
    options=(BOOK_OPTION,),
    run=find_text,
)

READ_PASSAGE = Tool(
    name="read_passage",
    description=(
        "Read about 250 words before and after a hit that a search returned in this question."
    ),
    parameters={
        "type": "object",
        "properties": {
            "hit": {"type": "string", "description": "A hit ID such as H2."},
        },
        "required": ["hit"],
    },
    progress="Reading the passage around {}…",
    argument="hit",
    run=read_passage,
)

SEARCH_BOOK = Tool(
    name="search_book",
    description=(
        "Find passages by meaning, in any language: for when find_text with the question's"
        " names and words finds nothing, or the question is in another language. Returns the"
        " closest passages with their IDs, page, chapter and text;"
        " they may be unrelated."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "What the passage is about, in any language; at most 300 characters."
                ),
            },
            BOOK_OPTION: _BOOK_PARAMETER,
        },
        "required": ["query"],
    },
    progress='Searching the book by meaning for "{}"…',
    progress_in_book='Searching “{title}” by meaning for "{value}"…',
    argument="query",
    options=(BOOK_OPTION,),
    run=search_book,
)


def _wikipedia_parameters(editions: tuple[str, ...]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "A title, author or character name; at most"
                    f" {MAX_WIKIPEDIA_QUERY_CHARS} characters."
                ),
            },
            EDITION_OPTION: {
                "type": "string",
                "enum": list(editions),
                "description": "The Wikipedia language edition to search.",
            },
        },
        "required": ["query", EDITION_OPTION],
    }


SEARCH_WIKIPEDIA = Tool(
    name="search_wikipedia",
    description=(
        "Search Wikipedia, at most twice per question: for other works, authors and background,"
        " never for this book's events. Returns each article's title, URL and opening section."
    ),
    parameters=_wikipedia_parameters((wikipedia.ENGLISH,)),
    parameters_for=lambda ctx: _wikipedia_parameters(ctx.editions),
    progress='Searching Wikipedia ({edition}) for "{}"…',
    progress_spoilers_off="Searching Wikipedia…",
    argument="query",
    options=(EDITION_OPTION,),
    run=search_wikipedia,
    not_run=_wikipedia_refused,
)

TOOLS: dict[str, Tool] = {
    tool.name: tool for tool in (FIND_TEXT, READ_PASSAGE, SEARCH_BOOK, FIND_BOOK, SEARCH_WIKIPEDIA)
}


def offered_tools(
    meaning: bool,
    wiki: bool = False,
    catalog: bool = False,
    recommendations: bool = False,
) -> dict[str, Tool]:
    left_out = {SEARCH_BOOK.name} if not meaning else set()
    if not wiki:
        left_out.add(SEARCH_WIKIPEDIA.name)
    tools = {name: tool for name, tool in TOOLS.items() if name not in left_out}
    if catalog:
        tools[SEARCH_CALIBRE.name] = SEARCH_CALIBRE
        if recommendations:
            tools[RECOMMEND_BOOKS.name] = RECOMMEND_BOOKS
    return tools
