"""A small Calibre library in a temp folder, named as current by faked Calibre settings."""

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from lexiflux.language.book_chat import calibre

SCHEMA = """
CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, path TEXT);
CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE books_authors_link (id INTEGER PRIMARY KEY, book INTEGER, author INTEGER);
CREATE TABLE languages (id INTEGER PRIMARY KEY, lang_code TEXT);
CREATE TABLE books_languages_link (
    id INTEGER PRIMARY KEY, book INTEGER, lang_code INTEGER, item_order INTEGER
);
CREATE TABLE data (id INTEGER PRIMARY KEY, book INTEGER, format TEXT, name TEXT);
"""


@dataclass
class FakeCalibre:
    root: Path
    library: Path = field(init=False)
    config: Path = field(init=False)

    def __post_init__(self) -> None:
        self.library = self.root / "Calibre Library"
        self.config = self.root / "calibre-config"
        self.library.mkdir(parents=True)
        self.config.mkdir(parents=True)
        with self.connect() as db:
            db.executescript(SCHEMA)
        (self.config / "global.py.json").write_text(
            json.dumps({"library_path": str(self.library)}),
            encoding="utf-8",
        )

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.library / "metadata.db")

    def add(
        self,
        book_id: int,
        title: str,
        authors: tuple[str, ...] = ("Unknown",),
        languages: tuple[str, ...] = (),
        files: dict[str, bytes] | None = None,
    ) -> int:
        folder = f"{authors[0]}/{title} ({book_id})"
        name = f"{title} - {authors[0]}"
        with self.connect() as db:
            db.execute("INSERT INTO books VALUES (?, ?, ?)", (book_id, title, folder))
            for author in authors:
                row = db.execute("SELECT id FROM authors WHERE name = ?", (author,)).fetchone()
                author_id = (
                    row[0]
                    if row
                    else db.execute("INSERT INTO authors (name) VALUES (?)", (author,)).lastrowid
                )
                db.execute(
                    "INSERT INTO books_authors_link (book, author) VALUES (?, ?)",
                    (book_id, author_id),
                )
            for order, code in enumerate(languages):
                row = db.execute("SELECT id FROM languages WHERE lang_code = ?", (code,)).fetchone()
                code_id = (
                    row[0]
                    if row
                    else db.execute(
                        "INSERT INTO languages (lang_code) VALUES (?)", (code,)
                    ).lastrowid
                )
                db.execute(
                    "INSERT INTO books_languages_link (book, lang_code, item_order) VALUES (?, ?, ?)",
                    (book_id, code_id, order),
                )
            for fmt, content in (files or {}).items():
                db.execute(
                    "INSERT INTO data (book, format, name) VALUES (?, ?, ?)",
                    (book_id, fmt, name),
                )
                path = self.library / folder / f"{name}.{fmt.lower()}"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
        return book_id

    def file(self, book_id: int, fmt: str) -> Path:
        with self.connect() as db:
            folder, name = db.execute(
                "SELECT b.path, d.name FROM books b JOIN data d ON d.book = b.id"
                " WHERE b.id = ? AND d.format = ?",
                (book_id, fmt),
            ).fetchone()
        return self.library / folder / f"{name}.{fmt.lower()}"

    def use(self, monkeypatch) -> "FakeCalibre":
        monkeypatch.setattr(calibre, "config_file", lambda: self.config / "global.py.json")
        return self
