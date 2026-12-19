import re
from dataclasses import dataclass

from lexiflux.language.term_context import text_with_line_breaks
from lexiflux.models import Book, BookPage

_TRAILING = re.compile(r"[^\w<&]*")
# Han, Hiragana, Katakana, Thai, Lao, Myanmar, Khmer: scripts written without spaces.
UNSPACED_SCRIPT = re.compile(
    "[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u19e0-\u19ff\u2e80-\u2fdf\u3005-\u3007"
    "\u3021-\u3029\u3038-\u303b\u3040-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff"
    "\ua9e0-\ua9ff\uaa60-\uaa7f\uf900-\ufaff\uff66-\uff9f\U00020000-\U000323af]",
)


@dataclass(frozen=True, order=True)
class WordPos:
    page: int
    word: int

    def to_dict(self) -> dict[str, int]:
        return {"page": self.page, "word": self.word}


class ScopeRefusedError(ValueError):
    pass


def page_text(page: BookPage, first: int, last: int) -> str:
    words = page.words
    content: str = page.content
    start = words[first][0]
    end = words[last][1]
    # Closing punctuation and quotes stay with the last word; the next word never does.
    end += _TRAILING.match(content, end).end() - end  # type: ignore[union-attr]
    return text_with_line_breaks(content[start:end])


class BookText:
    """The reader's copy of a book, readable only up to `limit` (inclusive); `None`: no text."""

    def __init__(self, book: Book, limit: WordPos | None) -> None:
        self.book = book
        self.limit = limit
        self._pages: dict[int, BookPage | None] = {}

    def page(self, number: int) -> BookPage | None:
        if number not in self._pages:
            self._pages[number] = BookPage.objects.filter(book=self.book, number=number).first()
        return self._pages[number]

    def cache(self, page: BookPage) -> None:
        self._pages[page.number] = page

    def permitted_words(self, number: int) -> int:
        if self.limit is None or number > self.limit.page:
            return 0
        page = self.page(number)
        if page is None:
            return 0
        if number == self.limit.page:
            return min(self.limit.word + 1, len(page.words))
        return len(page.words)

    def _neighbour(self, number: int, step: int) -> int | None:
        pages = BookPage.objects.filter(book=self.book)
        if step < 0:
            found = pages.filter(number__lt=number).order_by("-number").first()
        else:
            found = pages.filter(number__gt=number).order_by("number").first()
        if found is None:
            return None
        self._pages.setdefault(found.number, found)
        return found.number  # type: ignore[no-any-return]

    def clip(self, pos: WordPos) -> WordPos | None:
        if self.limit is None:
            return None
        return min(pos, self.limit)

    def step_back(self, pos: WordPos, words: int) -> WordPos:
        number, word = pos.page, pos.word
        while words > 0:
            if word >= words:
                return WordPos(number, word - words)
            words -= word
            previous = self._neighbour(number, -1)
            while previous is not None and not self.permitted_words(previous):
                previous = self._neighbour(previous, -1)
            if previous is None:
                return WordPos(number, 0)
            words -= 1
            number, word = previous, self.permitted_words(previous) - 1
        return WordPos(number, word)

    def step_forward(self, pos: WordPos, words: int) -> WordPos:
        number, word = pos.page, pos.word
        while words > 0:
            last = self.permitted_words(number) - 1
            if word + words <= last:
                return WordPos(number, word + words)
            words -= last - word
            following = self._neighbour(number, 1)
            while following is not None and not self.permitted_words(following):
                if self.limit is None or following > self.limit.page:
                    following = None
                    break
                following = self._neighbour(following, 1)
            if following is None:
                return WordPos(number, max(last, 0))
            words -= 1
            number, word = following, 0
        return WordPos(number, word)

    def _page_text(self, number: int, first: int, last: int) -> str:
        page = self.page(number)
        assert page is not None
        return page_text(page, first, last)

    def text(self, start: WordPos, end: WordPos) -> str:
        """Plain text from `start` to `end` inclusive, cut at the limit."""
        clipped = self.clip(end)
        if clipped is None or clipped < start:
            return ""
        parts = []
        number = start.page
        while number is not None and number <= clipped.page:
            count = self.permitted_words(number)
            if count:
                first = start.word if number == start.page else 0
                last = clipped.word if number == clipped.page else count - 1
                if first <= last:
                    parts.append(self._page_text(number, first, last))
            number = self._neighbour(number, 1)  # type: ignore[assignment]
        return "\n".join(part for part in parts if part)

    def chapter(self, pos: WordPos) -> str | None:
        """The last table-of-contents title at or before `pos` that the reader may see."""
        if self.limit is None:
            return None
        title = None
        for entry in self.book.toc or []:
            try:
                name, page, word = entry[0], int(entry[1]), int(entry[2])
            except (IndexError, TypeError, ValueError):
                continue
            mark = WordPos(page, word)
            if mark <= pos and mark <= self.limit:
                title = str(name)
        return title

    def last_word(self) -> WordPos | None:
        for page in BookPage.objects.filter(book=self.book).order_by("-number"):
            if page.words:
                self.cache(page)
                return WordPos(page.number, len(page.words) - 1)
        return None

    def end_before(self, number: int) -> WordPos | None:
        earlier = BookPage.objects.filter(book=self.book, number__lt=number).order_by("-number")
        for page in earlier.iterator(chunk_size=8):
            if page.words:
                self.cache(page)
                return WordPos(page.number, len(page.words) - 1)
        return None
