from dataclasses import dataclass, field
from typing import Any

from lexiflux.language.book_chat.book_text import WordPos

HIT_PREFIX = "H"
PREVIEW_CHARS = 200


@dataclass(frozen=True)
class Hit:
    id: str
    first: WordPos
    last: WordPos
    chapter: str | None
    context: str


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
        return {
            "kind": self.kind,
            "id": self.hit.id,
            "page": self.hit.first.page,
            "word": self.hit.first.word,
            "chapter": self.hit.chapter,
            "preview": _preview(self.hit.context),
        }


@dataclass(frozen=True)
class WebRead:
    url: str
    domain: str
    title: str
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "web",
            "domain": self.domain,
            "title": self.title,
            "url": self.url,
            "preview": _preview(self.text),
        }


@dataclass(frozen=True)
class ToolResult:
    text: str
    read: tuple[PassageRead | WebRead, ...] = ()


@dataclass
class Evidence:
    """What reached the model in this question: its hits by ID and the passages read."""

    hits: dict[str, Hit] = field(default_factory=dict)
    read: list[PassageRead | WebRead] = field(default_factory=list)

    def known_id(self, first: WordPos, last: WordPos) -> str | None:
        for hit in self.hits.values():
            if (hit.first, hit.last) == (first, last):
                return hit.id
        return None

    def commit(self, result: ToolResult) -> None:
        for entry in result.read:
            if isinstance(entry, WebRead):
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
