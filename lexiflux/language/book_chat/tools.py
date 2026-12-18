import math
from collections.abc import Callable
from dataclasses import dataclass, field
from html import escape, unescape
from typing import Any

import numpy as np
from django.db.models import TextField, Value
from django.db.models.functions import Replace

from lexiflux.language.book_chat import web_search as brave
from lexiflux.language.book_chat.book_text import UNSPACED_SCRIPT, BookText, WordPos
from lexiflux.language.book_chat.evidence import (
    HIT_PREFIX,
    Evidence,
    Hit,
    PassageRead,
    ToolResult,
    WebRead,
)
from lexiflux.language.book_chat.meaning import index as meaning_index
from lexiflux.language.book_chat.meaning.index import MeaningIndex, load_index
from lexiflux.language.book_chat.meaning.runtime import QUERY_PREFIX
from lexiflux.language.word_extractor import parse_words
from lexiflux.models import BookPage, html_to_text, normalize_for_search

MAX_HITS = 8
HIT_CONTEXT_WORDS = 15
READ_PASSAGE_WORDS = 250
MAX_TOOL_RESULT_CHARS = 6_000
MAX_MEANING_QUERY_CHARS = 300
MAX_MEANING_HITS = 5
MEANING_HIT_CHARS = 1_000
MEANING_QUERY_SECONDS = 20.0
MAX_WEB_QUERY_CHARS = 100
ONE_WEB_SEARCH = "Not run: one web search per question; answer with what you have."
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
    web_key: str | None = field(default=None, repr=False)
    web_searched: bool = False
    web_key_refused: bool = False
    spoilers: bool = False


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    progress: str
    argument: str
    run: Callable[[ToolContext, str], ToolResult]
    # The reply to a call refused before it runs; such a call shows no progress line.
    not_run: Callable[[ToolContext], str | None] = lambda _ctx: None
    # The progress line with spoilers off, when the argument itself could give the ending away.
    progress_spoilers_off: str | None = None

    def spec(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def parse(self, args: dict[str, Any]) -> str:
        """The tool's one argument; anything else the model sends is ignored."""
        value = args.get(self.argument)
        if not isinstance(value, str) or not value.strip():
            raise ToolArgumentError(f"`{self.argument}` must be a non-empty string")
        return " ".join(value.split())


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


def _hit_line(hit: Hit) -> str:
    where = f"{hit.id} (page {hit.first.page}, word {hit.first.word}"
    if hit.chapter:
        where += f', chapter "{hit.chapter}"'
    return f"{where}): {hit.context}"


def _new_hits(
    ctx: ToolContext,
    ranges: list[tuple[WordPos, WordPos]],
    context: Callable[[WordPos, WordPos], str],
) -> list[Hit]:
    hits = []
    new = 0
    for first, last in ranges:
        hit_id = ctx.evidence.known_id(first, last)
        if hit_id is None:
            new += 1
            hit_id = f"{HIT_PREFIX}{len(ctx.evidence.hits) + new}"
        hits.append(Hit(hit_id, first, last, ctx.text.chapter(first), context(first, last)))
    return hits


def _listed(header: Callable[[int], str], hits: list[Hit]) -> ToolResult | None:
    """The header and as many hits as fit, dropped from the end; None if not even one fits."""
    while hits:
        result = header(len(hits)) + "\n\n" + "\n\n".join(_hit_line(hit) for hit in hits)
        if len(result) <= MAX_TOOL_RESULT_CHARS:
            return ToolResult(result, tuple(PassageRead("hit", hit) for hit in hits))
        hits.pop()
    return None


def find_text(ctx: ToolContext, query: str) -> ToolResult:
    text = ctx.text
    words = query_words(query, _lang_code(text))
    if not words:
        return ToolResult(f'"{query}" has no words to search for.')
    if text.limit is None:
        return ToolResult("The reader has not reached any text of the book yet: nothing to search.")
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
    )
    listed = _listed(lambda count: f'{total} hit(s) for "{query}"; {count} listed:', hits)
    if listed is not None:
        return listed
    return ToolResult(
        f'{total} hit(s) for "{query}"; 0 listed: the first hit alone is too long to list.',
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


def _rows_before_limit(ctx: ToolContext) -> tuple[MeaningIndex, list[int]]:
    if ctx.index is None:
        ctx.index = load_index(ctx.text.book)
    if ctx.index is None:
        raise _NotSearchedError("Meaning search is not available for this book.")
    limit = ctx.text.limit
    rows = (
        []
        if limit is None
        else [row for row, (_first, last) in enumerate(ctx.index.chunks) if last <= limit]
    )
    if not rows:
        raise _NotSearchedError(
            "The reader has not reached any text of the book yet: nothing to search.",
        )
    return ctx.index, rows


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


def search_book(ctx: ToolContext, query: str) -> ToolResult:
    if len(query) > MAX_MEANING_QUERY_CHARS:
        return ToolResult(
            f"Not searched: a meaning search is at most {MAX_MEANING_QUERY_CHARS} characters.",
        )
    try:
        index, rows = _rows_before_limit(ctx)
        ranges = _closest(index, rows, _query_vector(ctx, query))
    except _NotSearchedError as exc:
        return ToolResult(str(exc))
    text = ctx.text
    hits = _new_hits(
        ctx,
        ranges,
        lambda first, last: _cut_at_word_end(text.text(first, last), MEANING_HIT_CHARS),
    )
    listed = _listed(
        lambda count: (
            f'The {count} passage(s) closest in meaning to "{query}", closest first.'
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
    text = ctx.text
    words = READ_PASSAGE_WORDS
    while words > 0:
        start = text.step_back(hit.first, words)
        end = text.step_forward(hit.last, words)
        result = f"Passage around {_hit_line(hit).split(':', 1)[0]}:\n{text.text(start, end)}"
        if len(result) <= MAX_TOOL_RESULT_CHARS:
            return ToolResult(result, (PassageRead("passage", hit),))
        words = words * 3 // 4
    return ToolResult(f"The passage around {hit.id} is too long to read.")


def _web_line(result: brave.WebResult) -> str:
    return f"{result.title}\n{result.url}\n{result.text}".rstrip()


def web_search(ctx: ToolContext, query: str) -> ToolResult:
    if len(query) > MAX_WEB_QUERY_CHARS:
        return ToolResult(
            f"Not searched: a web search is at most {MAX_WEB_QUERY_CHARS} characters.",
        )
    if ctx.web_key is None:
        return ToolResult("Not run: web search is not available in this question.")
    seconds = min(brave.SEARCH_SECONDS, ctx.remaining())
    if seconds <= 0:
        return ToolResult(f'Web search for "{query}": {brave.TIMED_OUT}.')
    ctx.web_searched = True
    try:
        results = brave.search(ctx.web_key, query, seconds)
    except brave.WebSearchError as exc:
        ctx.web_key_refused = ctx.web_key_refused or exc.reason == brave.KEY_REFUSED
        return ToolResult(f'Web search for "{query}": {exc.reason}.')
    while results:
        text = f'{len(results)} web result(s) for "{query}":\n\n' + "\n\n".join(
            _web_line(result) for result in results
        )
        if len(text) <= MAX_TOOL_RESULT_CHARS:
            return ToolResult(
                text,
                tuple(WebRead(r.url, r.domain, r.title, r.text) for r in results),
            )
        results.pop()
    return ToolResult(f'Web results for "{query}": the first alone is too long to list.')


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
        },
        "required": ["text"],
    },
    progress='Searching the book for "{}"…',
    argument="text",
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
        },
        "required": ["query"],
    },
    progress='Searching the book by meaning for "{}"…',
    argument="query",
    run=search_book,
)

WEB_SEARCH = Tool(
    name="web_search",
    description=(
        "Search the web once per question: for other works, authors and background, never for"
        " this book's events. Returns each page's title, URL and text."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": f"A web search query of at most {MAX_WEB_QUERY_CHARS} characters.",
            },
        },
        "required": ["query"],
    },
    progress='Searching the web for "{}"…',
    progress_spoilers_off="Searching the web…",
    argument="query",
    run=web_search,
    not_run=lambda ctx: ONE_WEB_SEARCH if ctx.web_searched else None,
)

TOOLS: dict[str, Tool] = {
    tool.name: tool for tool in (FIND_TEXT, READ_PASSAGE, SEARCH_BOOK, WEB_SEARCH)
}


def offered_tools(meaning: bool, web: bool = False) -> dict[str, Tool]:
    left_out = {SEARCH_BOOK.name} if not meaning else set()
    if not web:
        left_out.add(WEB_SEARCH.name)
    return {name: tool for name, tool in TOOLS.items() if name not in left_out}
