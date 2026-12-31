from dataclasses import dataclass, field
from typing import Any

from lexiflux.language.book_chat.book_text import WordPos

HIT_PREFIX = "H"
PREVIEW_CHARS = 200
MAX_OFFERS = 3


@dataclass(frozen=True)
class Hit:
    id: str
    first: WordPos
    last: WordPos
    chapter: str | None
    context: str
    # Another book's ID in this question and its title; None for the open book.
    book: str | None = None
    title: str | None = None


def _preview(text: str) -> str:
    preview = " ".join(text.split())
    if len(preview) > PREVIEW_CHARS:
        preview = preview[: PREVIEW_CHARS - 1].rstrip() + "…"
    return preview


@dataclass(frozen=True)
class PassageRead:
    kind: str
    hit: Hit

    def to_dict(self) -> dict[str, Any]:
        entry = {
            "kind": self.kind,
            "id": self.hit.id,
            "page": self.hit.first.page,
            "word": self.hit.first.word,
            "chapter": self.hit.chapter,
            "preview": _preview(self.hit.context),
        }
        if self.hit.title is not None:
            entry["book"] = self.hit.title
        return entry


@dataclass(frozen=True)
class WikipediaRead:
    edition: str
    title: str
    url: str
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "wikipedia",
            "edition": self.edition,
            "title": self.title,
            "url": self.url,
            "preview": _preview(self.text),
        }


@dataclass(frozen=True)
class CalibreOffer:
    calibre_id: int
    title: str
    author: str

    @property
    def search_id(self) -> str:
        return f"C{self.calibre_id}"

    def to_dict(self) -> dict[str, Any]:
        return {"calibre_id": self.calibre_id, "title": self.title, "author": self.author}


@dataclass(frozen=True)
class ToolResult:
    text: str
    read: tuple[PassageRead | WikipediaRead, ...] = ()
    offers: tuple[CalibreOffer, ...] = ()
    # Browsing a catalog grants search IDs without adding unrelated buttons.
    catalog: tuple[CalibreOffer, ...] = ()
    # Other books the model may now search: (ID in this question, book).
    books: tuple[tuple[str, Any], ...] = ()


@dataclass
class Evidence:
    """What reached the model in this question: its hits by ID and the passages read."""

    hits: dict[str, Hit] = field(default_factory=dict)
    read: list[PassageRead | WikipediaRead] = field(default_factory=list)
    offers: list[CalibreOffer] = field(default_factory=list)

    def known_id(self, first: WordPos, last: WordPos, book: str | None = None) -> str | None:
        for hit in self.hits.values():
            if (hit.first, hit.last, hit.book) == (first, last, book):
                return hit.id
        return None

    def commit(self, result: ToolResult) -> None:
        for offer in result.offers:
            known = {old.calibre_id for old in self.offers}
            if offer.calibre_id not in known and len(self.offers) < MAX_OFFERS:
                self.offers.append(offer)
        for entry in result.read:
            if isinstance(entry, WikipediaRead):
                self.read.append(entry)
                continue
            self.hits.setdefault(entry.hit.id, entry.hit)
            listed = next(
                (
                    index
                    for index, old in enumerate(self.read)
                    if isinstance(old, PassageRead) and old.hit.id == entry.hit.id
                ),
                None,
            )
            if listed is None:
                self.read.append(entry)
            elif entry.kind == "passage":
                self.read[listed] = entry
