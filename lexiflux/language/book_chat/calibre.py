"""The reader's Calibre library on this computer, read only."""

import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from django.conf import settings as django_settings

from lexiflux.lexiflux_settings import settings

logger = logging.getLogger(__name__)

FOLDER_FILE = Path(django_settings.BASE_DIR) / ".calibre" / "library"
CONVERT_SECONDS = 300.0
# The formats lexiflux imports, in the order they are tried.
READABLE_FORMATS = ("EPUB", "HTML", "TXT")

# Calibre stores ISO 639-2 codes; lexiflux's languages use Google's codes.
LANGUAGE_CODES = {
    "afr": "af", "alb": "sq", "sqi": "sq", "amh": "am", "ara": "ar", "arm": "hy", "hye": "hy",
    "asm": "as", "aym": "ay", "aze": "az", "bam": "bm", "baq": "eu", "eus": "eu", "bel": "be",
    "ben": "bn", "bho": "bho", "bos": "bs", "bul": "bg", "cat": "ca", "ceb": "ceb",
    "chi": "zh-CN", "zho": "zh-CN", "cos": "co", "hrv": "hr", "cze": "cs", "ces": "cs",
    "dan": "da", "div": "dv", "doi": "doi", "dut": "nl", "nld": "nl", "eng": "en", "epo": "eo",
    "est": "et", "ewe": "ee", "fil": "fil", "fin": "fi", "fre": "fr", "fra": "fr", "fry": "fy",
    "glg": "gl", "geo": "ka", "kat": "ka", "ger": "de", "deu": "de", "gre": "el", "ell": "el",
    "grn": "gn", "guj": "gu", "hat": "ht", "hau": "ha", "haw": "haw", "heb": "he", "hin": "hi",
    "hmn": "hmn", "hun": "hu", "ice": "is", "isl": "is", "ibo": "ig", "ilo": "ilo",
    "ind": "id", "gle": "ga", "ita": "it", "jpn": "ja", "jav": "jv", "kan": "kn", "kaz": "kk",
    "khm": "km", "kin": "rw", "gom": "gom", "kor": "ko", "kri": "kri", "kur": "ku", "ckb": "ckb",
    "kir": "ky", "lao": "lo", "lat": "la", "lav": "lv", "lin": "ln", "lit": "lt", "lug": "lg",
    "ltz": "lb", "mac": "mk", "mkd": "mk", "mai": "mai", "mlg": "mg", "may": "ms", "msa": "ms",
    "mal": "ml", "mlt": "mt", "mao": "mi", "mri": "mi", "mar": "mr", "mni": "mni-Mtei",
    "lus": "lus", "mon": "mn", "bur": "my", "mya": "my", "nep": "ne", "nor": "no", "nob": "no",
    "nno": "no", "nya": "ny", "ori": "or", "orm": "om", "pus": "ps", "per": "fa", "fas": "fa",
    "pol": "pl", "por": "pt", "pan": "pa", "que": "qu", "rum": "ro", "ron": "ro", "rus": "ru",
    "smo": "sm", "san": "sa", "gla": "gd", "nso": "nso", "srp": "sr", "sot": "st", "sna": "sn",
    "snd": "sd", "sin": "si", "slo": "sk", "slk": "sk", "slv": "sl", "som": "so", "spa": "es",
    "sun": "su", "swa": "sw", "swe": "sv", "tgl": "tl", "tgk": "tg", "tam": "ta", "tat": "tt",
    "tel": "te", "tha": "th", "tir": "ti", "tso": "ts", "tur": "tr", "tuk": "tk", "aka": "ak",
    "ukr": "uk", "urd": "ur", "uig": "ug", "uzb": "uz", "vie": "vi", "wel": "cy", "cym": "cy",
    "xho": "xh", "yid": "yi", "yor": "yo", "zul": "zu",
}  # fmt: skip


class CalibreReadError(RuntimeError):
    pass


@dataclass(frozen=True)
class CalibreBook:
    id: int
    title: str
    authors: tuple[str, ...]
    languages: tuple[str, ...]
    path: str
    # Calibre's format name -> the file's name without extension.
    formats: dict[str, str]
    library: Path
    library_uuid: UUID | None = None
    book_uuid: UUID | None = None

    @property
    def author(self) -> str:
        return " & ".join(self.authors)

    def language_code(self) -> str | None:
        for code in self.languages:
            if mapped := LANGUAGE_CODES.get(code.lower()):
                return mapped
        return None


def available() -> bool:
    """Calibre is the reader's only in single-user mode: in multi-user mode the disk is nobody's."""
    return bool(settings.lexiflux.skip_auth)


def config_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Preferences" / "calibre"
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "calibre"
    base = os.environ.get("XDG_CONFIG_HOME", "").strip() or Path.home() / ".config"
    return Path(base) / "calibre"


def custom_folder() -> Path | None:
    try:
        return Path(FOLDER_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def save_folder(folder: Path | None) -> None:
    if folder is None:
        FOLDER_FILE.unlink(missing_ok=True)
        return
    FOLDER_FILE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=FOLDER_FILE.parent) as directory:
        path = Path(directory) / "library"
        path.write_text(str(folder), encoding="utf-8")
        path.replace(FOLDER_FILE)


def config_file() -> Path:
    return config_dir() / "global.py.json"


def detected_folder() -> Path | None:
    """The library Calibre's own settings name as current, or None."""
    try:
        values = json.loads(config_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    path = values.get("library_path") if isinstance(values, dict) else None
    if not isinstance(path, str) or not path:
        return None
    return Path(path).expanduser()


def library_dir() -> Path | None:
    library = custom_folder() or detected_folder()
    return library if library and (library / "metadata.db").is_file() else None


def show_book_url(folder: Path, book_id: int) -> str:
    """Select the record in Calibre, even when its ebook file is missing."""
    if type(book_id) is not int or not 0 < book_id < 2**63:
        return ""
    name = folder.name.replace(" ", "_")
    if not name or name == "_" or name in {".", ".."}:
        return ""
    try:
        settings_file = config_dir() / "gui.json"
        usage = json.loads(settings_file.read_text(encoding="utf-8")).get("library_usage_stats", {})
        for path in usage:
            other = Path(path)
            if (
                other.name.replace(" ", "_").casefold() == name.casefold()
                and other.resolve() != folder.resolve()
            ):
                return ""
    except FileNotFoundError:
        pass
    except (AttributeError, ValueError, OSError, TypeError, RuntimeError):
        return ""
    if not (name.isascii() and name.replace("_", "").isalnum() and not name.startswith("_hex_")):
        name = "_hex_-" + name.encode("utf-8").hex()
    return f"calibre://show-book/{name}/{book_id}"


def connect_library(library: Path) -> sqlite3.Connection:
    uri = (library / "metadata.db").resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


_BOOKS_SQL = """
SELECT b.id, b.title, b.path,
  (SELECT group_concat(name, char(31)) FROM (
     SELECT a.name AS name FROM books_authors_link l JOIN authors a ON a.id = l.author
     WHERE l.book = b.id ORDER BY l.id)),
  (SELECT group_concat(code, char(31)) FROM (
     SELECT g.lang_code AS code FROM books_languages_link l JOIN languages g ON g.id = l.lang_code
     WHERE l.book = b.id ORDER BY l.item_order)),
  (SELECT group_concat(format || char(30) || name, char(31)) FROM data WHERE book = b.id)
FROM books b
"""


def _split(value: str | None) -> tuple[str, ...]:
    return tuple(part for part in (value or "").split("\x1f") if part)


def source_ids(library_id: object, book_id: object) -> tuple[UUID | None, UUID | None]:
    try:
        return UUID(str(library_id)), UUID(str(book_id))
    except ValueError:
        return None, None


def _sql(connection: sqlite3.Connection) -> str:
    if (
        any(row[1] == "uuid" for row in connection.execute("PRAGMA table_info(books)"))
        and connection.execute("PRAGMA table_info(library_id)").fetchone()
    ):
        return _BOOKS_SQL.replace(
            "FROM books b",
            ",(SELECT uuid FROM library_id LIMIT 1),b.uuid FROM books b",
        )
    return _BOOKS_SQL.replace("FROM books b", ",NULL,NULL FROM books b")


def _row(row: tuple, library: Path) -> CalibreBook:
    book_id, title, path, authors, languages, formats, lid, bid = row
    library_uuid, book_uuid = source_ids(lid, bid)
    return CalibreBook(
        id=int(book_id),
        library=library,
        library_uuid=library_uuid,
        book_uuid=book_uuid,
        title=str(title or ""),
        authors=_split(authors),
        languages=_split(languages),
        path=str(path or ""),
        formats=dict(tuple(item.split("\x1e", 1)) for item in _split(formats) if "\x1e" in item),
    )


def records(connection: sqlite3.Connection, library: Path) -> list[CalibreBook]:
    return [_row(row, library) for row in connection.execute(_sql(connection) + " ORDER BY b.id")]


def _query(where: str = "", params: tuple = ()) -> list[CalibreBook]:
    library = library_dir()
    if library is None:
        return []
    try:
        with connect_library(library) as connection:
            rows = connection.execute(_sql(connection) + where, params).fetchall()
    except sqlite3.Error as error:
        logger.info("could not read the Calibre library: %s", error)
        return []
    return [_row(row, library) for row in rows]


def catalog_size() -> int | None:
    """Only advertise a catalog the current reader can actually query."""
    if not available() or (library := library_dir()) is None:
        return None
    return record_count(library)


def record_count(library: Path) -> int | None:
    try:
        with connect_library(library) as connection:
            connection.execute(_BOOKS_SQL + " LIMIT 0")
            return int(connection.execute("SELECT count(*) FROM books").fetchone()[0])
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        return None


def all_books() -> list[CalibreBook]:
    """Every book's title and authors; empty when there is no readable Calibre library."""
    return _query(" ORDER BY b.id")


def book(book_id: int) -> CalibreBook | None:
    found = _query(" WHERE b.id = ?", (book_id,))
    return found[0] if found else None


def book_file(record: CalibreBook, fmt: str) -> Path | None:
    name = record.formats.get(fmt)
    if name is None:
        return None
    library = record.library.resolve()
    path = (library / record.path / f"{name}.{fmt.lower()}").resolve()
    return path if path.is_relative_to(library) and path.is_file() else None


def converter() -> Path | None:
    """Calibre's own ebook-convert, when Calibre is installed."""
    if found := shutil.which("ebook-convert"):
        return Path(found)
    candidates = {
        "darwin": [Path("/Applications/calibre.app/Contents/MacOS/ebook-convert")],
        "win32": [
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
            / "Calibre2/ebook-convert.exe",
        ],
    }.get(sys.platform, [Path("/opt/calibre/ebook-convert")])
    return next((path for path in candidates if path.is_file()), None)


def run_converter(program: Path, source: Path, target: Path) -> None:
    subprocess.run(  # noqa: S603
        [str(program), str(source), str(target)],
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=CONVERT_SECONDS,
    )


def _convert_order(fmt: str) -> tuple[int, str]:
    preferred = ("AZW3", "MOBI", "AZW", "FB2", "DOCX", "RTF", "PRC", "HTMLZ", "ODT", "PDF")
    return (preferred.index(fmt) if fmt in preferred else len(preferred), fmt)


def source_file(record: CalibreBook) -> Path:
    for fmt in READABLE_FORMATS:
        if path := book_file(record, fmt):
            return path
    for fmt in sorted(record.formats, key=_convert_order):
        if not fmt.startswith("ORIGINAL_") and (source := book_file(record, fmt)):
            return source
    raise CalibreReadError("the book has no file")


def readable_file(record: CalibreBook, workdir: Path) -> Path:
    """Convert only when there is no directly readable file."""
    source = source_file(record)
    if source.suffix[1:].upper() in READABLE_FORMATS:
        return source
    if source.suffix.lower() == ".doc" and sys.platform == "darwin":
        target = workdir / "converted.txt"
        try:
            subprocess.run(  # noqa: S603
                [
                    "/usr/bin/textutil",
                    "-convert",
                    "txt",
                    "-encoding",
                    "UTF-8",
                    "-noload",
                    "-nostore",
                    "-output",
                    str(target),
                    str(source),
                ],
                check=True,
                timeout=CONVERT_SECONDS,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise CalibreReadError("Word document conversion failed") from exc
        return target
    program = converter()
    if program is None:
        raise CalibreReadError("no format lexiflux reads and no Calibre converter")
    target = workdir / "converted.epub"
    try:
        run_converter(program, source, target)
    except subprocess.TimeoutExpired as error:
        raise CalibreReadError("the conversion took too long") from error
    except (OSError, subprocess.CalledProcessError) as error:
        raise CalibreReadError(f"the conversion failed: {error}") from error
    if target.is_file():
        return target
    raise CalibreReadError("the conversion made no file")
