"""Original forms and frequency-only postings. No passage text or reader word positions."""

import hashlib
import json
import re
import sqlite3
import unicodedata
import zlib
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import groupby

import regex
from django.db import transaction
from lxml import etree, html
from lxml.html.defs import block_tags

from lexiflux.models import Book, BookDiscovery

TOKENIZER = 1
EXTRACTION = 2
POSTINGS = 1
VERSION = f"{TOKENIZER}.{EXTRACTION}.{POSTINGS}"
# Segment runs without word boundaries using graphemes. Index adjacent pairs for
# names and longer queries, keeping counts for each distinct token length.
_UNSPACED = r"[\p{Han}\p{Hiragana}\p{Katakana}\p{Thai}\p{Lao}\p{Khmer}\p{Myanmar}]"
_TOKENS = regex.compile(rf"{_UNSPACED}+|(?:(?!{_UNSPACED})[\p{{L}}\p{{M}}\p{{N}}])+")
_GRAPHEME = regex.compile(r"\X")
_SCRIPT = regex.compile(_UNSPACED)


_NOT_WORD = re.compile(r"[\W_]+")
# Letters with no decomposition into a base letter and an accent.
_FOLDED = str.maketrans({"đ": "d", "ø": "o", "ł": "l", "ß": "ss"})


def metadata_words(text: str) -> list[str]:
    plain = "".join(
        char
        for char in unicodedata.normalize("NFKD", text.casefold().translate(_FOLDED))
        if not unicodedata.combining(char)
    )
    return _NOT_WORD.sub(" ", plain).split()


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def tokens(text: str) -> Iterator[str]:
    for item in _TOKENS.finditer(text):
        word = item.group()
        if _SCRIPT.match(word):
            parts = _GRAPHEME.findall(word)
            yield from parts
            yield from (a + b for a, b in zip(parts, parts[1:], strict=False))
        else:
            yield word


@dataclass
class Document:
    counts: Counter[str]
    digest: str

    @classmethod
    def parse(cls, text: str) -> "Document":
        plain = " ".join(text.split())
        return cls(
            Counter(tokens(plain)),
            hashlib.sha256(plain.encode()).hexdigest() if plain else "",
        )


CONTINUATION = 128


def packed(rows: Iterable[tuple[int, int]]) -> bytes:
    buffer = bytearray()
    previous = 0
    for key, count in rows:
        for number in (key - previous, count):
            value = number
            if value <= 0:
                raise ValueError("Postings must be positive and ordered")
            while value >= CONTINUATION:
                buffer.append(128 | value & 127)
                value >>= 7
            buffer.append(value)
        previous = key
    return bytes(buffer)


def unpacked(data: bytes) -> Iterator[tuple[int, int]]:
    key = value = shift = 0
    is_count = False
    for byte in data:
        value |= (byte & 127) << shift
        if byte & 128:
            shift += 7
            continue
        if is_count:
            yield key, value
        else:
            key += value
        value = shift = 0
        is_count = not is_count
    if shift or is_count:
        raise ValueError("Truncated posting")


SCHEMA = """
CREATE TABLE IF NOT EXISTS vocabulary (
    lookup TEXT, form TEXT, segment INTEGER, frequency INTEGER, postings BLOB,
    PRIMARY KEY(lookup,form,segment)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY, signature TEXT, segment INTEGER, length INTEGER, digest TEXT
);
"""
SEGMENT_SIZE = 16


def append(db: sqlite3.Connection, batch: dict[int, tuple[str, Document]]) -> None:
    """Publish one immutable segment and retire replaced document versions atomically."""
    rows: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for key in sorted(batch):
        for form, count in batch[key][1].counts.items():
            rows[form].append((key, count))
    if not batch:
        return
    with db:
        # Never reuse a segment number after deleting the last document of a segment.
        db.execute("CREATE TABLE IF NOT EXISTS segments(last INTEGER)")
        db.execute("UPDATE segments SET last=last+1")
        if not (row := db.execute("SELECT last FROM segments").fetchone()):
            segment = db.execute("SELECT coalesce(max(segment),0)+1 FROM vocabulary").fetchone()[0]
            db.execute("INSERT INTO segments VALUES (?)", (segment,))
        else:
            segment = row[0]
        db.executemany(
            "INSERT OR REPLACE INTO documents VALUES (?,?,?,?,?)",
            (
                (key, signature, segment, sum(doc.counts.values()), doc.digest)
                for key, (signature, doc) in batch.items()
            ),
        )
        db.executemany(
            "INSERT INTO vocabulary VALUES (?,?,?,?,?)",
            (
                (normalize(form), form, segment, len(items), packed(items))
                for form, items in rows.items()
            ),
        )


def compact(db: sqlite3.Connection) -> None:
    """Stream forms in order, retaining only live documents. Roll back on interruption."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        live = dict(db.execute("SELECT id,segment FROM documents"))
        db.execute("ALTER TABLE vocabulary RENAME TO old_vocab")
        db.execute(SCHEMA.split(";", maxsplit=1)[0])
        cursor = db.execute("SELECT * FROM old_vocab ORDER BY lookup,form,segment")
        for (lookup, form), group in groupby(cursor, lambda row: (row[0], row[1])):
            rows = sorted(
                (k, n) for _, _, s, _, blob in group for k, n in unpacked(blob) if live.get(k) == s
            )
            if rows:
                db.execute(
                    "INSERT INTO vocabulary VALUES (?,?,1,?,?)",
                    (lookup, form, len(rows), packed(rows)),
                )
        db.execute("UPDATE documents SET segment=1")
        db.execute("DROP TABLE old_vocab")
        db.execute("DROP TABLE IF EXISTS segments")


_BLOCKS = (block_tags - {"del", "ins"}) | {
    "article",
    "aside",
    "br",
    "figcaption",
    "figure",
    "footer",
    "header",
    "main",
    "nav",
    "section",
}


def plain(markup: str | bytes) -> str:
    """Extract edition text identically from Calibre markup and imported pages."""
    if not markup.strip():
        return ""
    raw = markup.encode() if isinstance(markup, str) else markup
    root = html.document_fromstring(raw, parser=html.HTMLParser(encoding="utf-8"))
    etree.strip_elements(root, "style", "script", "head", "svg", with_tail=False)
    # Separate blocks, but keep inline text and punctuation exactly as written.
    for block in root.iter(*_BLOCKS):
        block.text = " " + (block.text or "")
        block.tail = " " + (block.tail or "")
    return " ".join("".join(root.itertext()).split())


def imported_text(book: Book) -> str:
    return " ".join(
        plain(s) for s in book.pages.order_by("number").values_list("content", flat=True)
    )


def index_import(book: "Book") -> None:
    """One compressed document per import so access can precede vocabulary reads."""
    version = book.current_text_hash()
    document = Document.parse(imported_text(book))
    forms = zlib.compress(
        json.dumps(document.counts, ensure_ascii=False, separators=(",", ":")).encode(),
    )
    with transaction.atomic():
        if Book.objects.select_for_update().filter(pk=book.pk, text_hash=version).exists():
            BookDiscovery.objects.update_or_create(
                book=book,
                defaults={
                    "digest": document.digest,
                    "version": VERSION,
                    "length": sum(document.counts.values()),
                    "forms": forms,
                },
            )
