"""Local search cache. Never write Calibre's database or create reader books here."""

import hashlib
import json
import shutil
import sqlite3
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

import chardet
import numpy as np
from lxml import etree, html

from lexiflux.ebook.book_loader_epub import read_epub
from lexiflux.language.book_chat import calibre, catalog_ocr, lexicon, vector_codec
from lexiflux.language.book_chat.lexicon import plain
from lexiflux.language.book_chat.meaning import runtime
from lexiflux.language.book_chat.meaning.chunks import MAX_CHUNK_WEIGHT, weight

VERSION = f"{runtime.REVISION}-catalog-1"
DESCRIPTION_LIMIT = 1200
OVERLAP = 80
SCHEMA = """
CREATE TABLE IF NOT EXISTS control (
    id INTEGER PRIMARY KEY, paused INTEGER DEFAULT 0, requested INTEGER DEFAULT 1,
    scanned REAL DEFAULT 0, state TEXT DEFAULT 'waiting', title TEXT DEFAULT '',
    percent INTEGER DEFAULT 0, message TEXT DEFAULT ''
);
INSERT OR IGNORE INTO control (id) VALUES (1);
CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY, signature TEXT NOT NULL, description TEXT NOT NULL,
    metadata BLOB, summary BLOB, error TEXT
);
CREATE TABLE IF NOT EXISTS batches (
    book INTEGER REFERENCES books(id) ON DELETE CASCADE,
    start INTEGER, vectors BLOB NOT NULL, PRIMARY KEY(book, start)
);
"""


def cache_path(folder: Path) -> Path:
    key = hashlib.sha256(str(folder.resolve()).encode()).hexdigest()
    return calibre.FOLDER_FILE.parent / f"{key}.sqlite3"


def active_path(folder: Path) -> Path:
    base = cache_path(folder)
    marker = base.with_suffix(".generation")
    if marker.exists():
        name = marker.read_text(encoding="utf8")
        if (
            name.startswith(base.stem + "-")
            and Path(name).name == name
            and name.endswith(".sqlite3")
        ):
            candidate = base.with_name(name)
            if candidate.is_file():
                return candidate
    return base


def passage_bits(db: sqlite3.Connection) -> int:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == 1:
        return vector_codec.BASELINE
    if version // 100 != vector_codec.ENCODING or version % 100 not in vector_codec.WIDTHS:
        raise ValueError("Unknown vector codec")
    return version % 100


@contextmanager
def connect(folder: Path) -> Iterator[sqlite3.Connection]:
    path = active_path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        if not db.execute("PRAGMA user_version").fetchone()[0]:
            db.execute(f"PRAGMA page_size={vector_codec.PAGE_SIZE}")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            db.execute(f"PRAGMA user_version={vector_codec.DEFAULT_VERSION}")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='documents'").fetchone():
            db.executescript(lexicon.SCHEMA)
        yield db


def _description(markup: str | bytes) -> str:
    # Keep existing metadata vectors valid across changes to edition extraction.
    if not markup.strip():
        return ""
    raw = markup.encode() if isinstance(markup, str) else markup
    root = html.fromstring(raw, parser=html.HTMLParser(encoding="utf-8"))
    etree.strip_elements(root, "style", "script", "head", with_tail=False)
    return " ".join(" ".join(root.itertext()).split())


def _descriptions(db: sqlite3.Connection) -> dict[int, str]:
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    descriptions = {}
    if "comments" in tables:
        for book, text in db.execute("SELECT book,text FROM comments WHERE text IS NOT NULL"):
            try:
                descriptions[book] = _description(text)[:DESCRIPTION_LIMIT]
            except (etree.Error, ValueError):
                continue
    if {"tags", "books_tags_link"} <= tables:
        for book, tags in db.execute(
            "SELECT l.book, group_concat(t.name, ', ') FROM books_tags_link l"
            " JOIN tags t ON l.tag=t.id GROUP BY l.book",
        ):
            descriptions[book] = f"{tags}. {descriptions.get(book, '')}"[:DESCRIPTION_LIMIT]
    return descriptions


def fingerprint(record: calibre.CalibreBook) -> str:
    try:
        path = calibre.source_file(record)
        info = path.stat()
        source: tuple[object, ...] | None = (str(path), info.st_size, info.st_mtime_ns)
        if path.suffix.lower() == ".epub" and (pdf := calibre.book_file(record, "PDF")):
            pdf_info = pdf.stat()
            source += ((str(pdf), pdf_info.st_size, pdf_info.st_mtime_ns),)
    except (calibre.CalibreReadError, OSError, ValueError, RuntimeError):
        source = None
    return json.dumps([VERSION, record.title, record.author, record.languages, source])


@dataclass(frozen=True)
class Entry:
    record: calibre.CalibreBook
    signature: str
    description: str

    def metadata(self) -> str:
        return f"{self.record.title} by {self.record.author}. {self.description}"


def snapshot(folder: Path) -> dict[int, Entry]:
    # A disconnected drive or a locked catalog must never look like an empty catalog.
    with closing(calibre.connect_library(folder)) as db:
        db.execute("BEGIN")
        records = calibre.records(db, folder)
        descriptions = _descriptions(db)
    return {r.id: Entry(r, fingerprint(r), descriptions.get(r.id, "")) for r in records}


def _extract(path: Path) -> str:
    if path.suffix.lower() == ".epub":
        epub = read_epub(str(path))
        parts = []
        for identifier, _ in epub.spine:
            item = epub.get_item_with_id(identifier)
            if item is not None:
                parts.append(plain(item.get_content()))
        return " ".join(parts)
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        encoding = chardet.detect(data[:65536]).get("encoding") or "utf-8"
        text = data.decode(encoding, errors="replace")
    return plain(text) if path.suffix.lower() == ".html" else text


def generated(db: sqlite3.Connection, folder: Path) -> list[dict[str, str | int]]:
    result = []
    if (calibre.FOLDER_FILE.parent / "ocr").is_dir():
        try:
            with closing(calibre.connect_library(folder)) as library:
                existing = {
                    row[0] for row in library.execute("SELECT book FROM data WHERE format='EPUB'")
                }
        except (OSError, sqlite3.Error):
            return []
        for key, signature in db.execute(
            "SELECT id,signature FROM books WHERE signature LIKE '%.pdf%'",
        ):
            _, title, _, languages, source = json.loads(signature)
            if key not in existing and source and Path(source[0]).suffix.lower() == ".pdf":
                path = catalog_ocr.location(key, *source, tuple(languages))
                if path.is_file():
                    result.append({"id": key, "title": title, "token": path.stem})
    return result


def _readable(record: calibre.CalibreBook, work: Path) -> tuple[Path, str | None]:
    """Prefer EPUB, but some Calibre conversions just wrap images in HTML."""
    source = calibre.source_file(record)
    if source.suffix.lower() == ".epub" and (pdf := calibre.book_file(record, "PDF")):
        text = _extract(source)
        if text.strip():
            return source, text
        source = pdf
        record = replace(record, formats={"PDF": record.formats["PDF"]})
    if source.suffix.lower() != ".pdf":
        return calibre.readable_file(record, work), None
    cached = catalog_ocr.cached(record, source)
    if cached.is_file():
        return cached, None
    if program := shutil.which("pdftotext"):
        output = work / "text.txt"
        subprocess.run(  # noqa: S603
            [program, "-enc", "UTF-8", str(source), str(output)],
            check=True,
            timeout=calibre.CONVERT_SECONDS,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        text = output.read_text(encoding="utf-8")
    else:
        output = calibre.readable_file(record, work)
        text = _extract(output)
    if text.strip():
        return output, text
    epub = catalog_ocr.generate(record, source, work)
    text = _extract(epub)
    if text.strip() and cached == catalog_ocr.cached(record, source):
        catalog_ocr.publish(epub, cached)
    return epub, text


def for_import(record: calibre.CalibreBook, work: Path) -> Path:
    source = calibre.source_file(record)
    if source.suffix.lower() == ".pdf":
        cached = catalog_ocr.cached(record, source)
        if cached.is_file():
            return cached
    if source.suffix.lower() == ".epub" and "PDF" in record.formats:
        return _readable(record, work)[0]
    return calibre.readable_file(record, work)


def read_text(record: calibre.CalibreBook, work: Path) -> str:
    path, text = _readable(record, work)
    return _extract(path) if text is None else text


def lexical_document(record: calibre.CalibreBook) -> lexicon.Document:
    """Backfill just word counts, without rebuilding chunks or passage vectors."""
    with tempfile.TemporaryDirectory() as folder:
        try:
            return lexicon.Document.parse(read_text(record, Path(folder)))
        except Exception:  # noqa: BLE001
            # Record the lexical failure independently of semantic coverage.
            return lexicon.Document.parse("")


class Passages(list[str]):
    def __init__(self, text: str) -> None:
        super().__init__()
        self.document = lexicon.Document.parse(text)


def passages(record: calibre.CalibreBook) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="lexiflux-index-") as work:
        text = " ".join(read_text(record, Path(work)).split())
    if not text:
        raise calibre.CalibreReadError("No readable text")
    chunks = Passages(text)
    start = 0
    while start < len(text):
        end = min(start + MAX_CHUNK_WEIGHT, len(text))
        while (size := weight(text[start:end])) > MAX_CHUNK_WEIGHT:
            end = start + (end - start) * MAX_CHUNK_WEIGHT // size
        if end < len(text):
            boundary = text.rfind(" ", start + (end - start) // 2, end)
            if boundary > start:
                end = boundary
        chunks.append(text[start:end])
        if end == len(text):
            break
        start = end - OVERLAP
    return chunks


def failures(db: sqlite3.Connection, folder: Path) -> list[dict[str, str | int]]:
    problems = []
    for book_id, signature, error in db.execute(
        "SELECT id,signature,error FROM books WHERE error IS NOT NULL ORDER BY id",
    ):
        _, title, _, _, source = json.loads(signature)
        if not source:
            issue = "missing"
        elif error.startswith("OCR") or (
            error == "No readable text" and Path(source[0]).suffix.lower() == ".pdf"
        ):
            issue = "scan"
        elif error == "the conversion took too long":
            issue = "timeout"
        elif "conversion" in error or "converter" in error:
            issue = "conversion"
        else:
            issue = "unreadable"
        problems.append(
            {
                "id": book_id,
                "title": title,
                "issue": issue,
                "url": calibre.show_book_url(folder, book_id),
            },
        )
    return problems


def vectors(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype=np.float16).reshape(-1, runtime.DIMENSIONS).astype(np.float32)
