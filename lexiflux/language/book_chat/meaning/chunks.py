from collections.abc import Iterator
from dataclasses import dataclass

from lexiflux.language.book_chat.book_text import UNSPACED_SCRIPT, WordPos, page_text
from lexiflux.language.term_context import _BLOCK_TAG
from lexiflux.models import Book, BookPage

CHUNKING_VERSION = 2
MAX_CHUNK_WEIGHT = 1_000
UNSPACED_WEIGHT = 3


@dataclass(frozen=True)
class Chunk:
    first: WordPos
    last: WordPos
    text: str


@dataclass(frozen=True)
class _Unit:
    first: WordPos
    last: WordPos
    text: str
    # False for a piece of a sentence longer than a chunk.
    whole: bool


def weight(text: str) -> int:
    return len(text) + (UNSPACED_WEIGHT - 1) * len(UNSPACED_SCRIPT.findall(text))


def _plain(page: BookPage, first: int, last: int) -> str:
    return " ".join(page_text(page, first, last).split())


def _sentences(page: BookPage) -> Iterator[tuple[int, int]]:
    """The reader's sentences, also ended by a paragraph end (a block element or line break)."""
    mapping = page.word_sentence_mapping
    words = page.words
    start = 0
    for index in range(1, len(words) + 1):
        if (
            index == len(words)
            or mapping.get(index) != mapping.get(start)
            or _BLOCK_TAG.search(page.content, words[index - 1][1], words[index][0])
        ):
            yield start, index - 1
            start = index


def _units(page: BookPage) -> Iterator[_Unit]:
    for first, last in _sentences(page):
        text = _plain(page, first, last)
        if weight(text) <= MAX_CHUNK_WEIGHT:
            yield _Unit(WordPos(page.number, first), WordPos(page.number, last), text, True)
            continue
        start = first
        while start <= last:
            end = start
            text = _plain(page, start, end)
            while end < last and weight(next_text := _plain(page, start, end + 1)) <= (
                MAX_CHUNK_WEIGHT
            ):
                end += 1
                text = next_text
            yield _Unit(WordPos(page.number, start), WordPos(page.number, end), text, False)
            start = end + 1


def _joined_weight(units: list[_Unit]) -> int:
    return sum(weight(unit.text) for unit in units) + len(units) - 1


def chunks_of(units: list[_Unit]) -> list[Chunk]:
    groups: list[list[_Unit]] = []
    index = 0
    while index < len(units):
        unit = units[index]
        if not unit.whole:
            groups.append([unit])
            index += 1
            continue
        previous = groups[-1] if groups else []
        repeat = [previous[-1]] if len(previous) > 1 else []
        members = repeat if _joined_weight([*repeat, unit]) <= MAX_CHUNK_WEIGHT else []
        while (
            index < len(units)
            and units[index].whole
            and _joined_weight([*members, units[index]]) <= MAX_CHUNK_WEIGHT
        ):
            members.append(units[index])
            index += 1
        groups.append(members)
    return [
        Chunk(group[0].first, group[-1].last, " ".join(unit.text for unit in group))
        for group in groups
    ]


def book_chunks(book: Book) -> list[Chunk]:
    units: list[_Unit] = []
    for page in BookPage.objects.filter(book=book).order_by("number"):
        if page.words:
            units.extend(_units(page))
    return chunks_of(units)
