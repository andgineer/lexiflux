"""The reader's Calibre library on this computer, read only."""

import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from lexiflux.lexiflux_settings import settings

logger = logging.getLogger(__name__)

CONFIG_DIR_ENV = "CALIBRE_CONFIG_DIRECTORY"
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
    if configured := os.environ.get(CONFIG_DIR_ENV, "").strip():
        return Path(configured).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Preferences" / "calibre"
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "calibre"
    base = os.environ.get("XDG_CONFIG_HOME", "").strip() or Path.home() / ".config"
    return Path(base) / "calibre"


def library_dir() -> Path | None:
    """The library Calibre's own settings name as current, or None."""
    try:
        values = json.loads((config_dir() / "global.py.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    path = values.get("library_path") if isinstance(values, dict) else None
    if not isinstance(path, str) or not path:
        return None
    library = Path(path).expanduser()
    return library if (library / "metadata.db").is_file() else None


def _connect(library: Path) -> sqlite3.Connection:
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


def _row(row: tuple) -> CalibreBook:
    book_id, title, path, authors, languages, formats = row
    return CalibreBook(
        id=int(book_id),
        title=str(title or ""),
        authors=_split(authors),
        languages=_split(languages),
        path=str(path or ""),
        formats=dict(tuple(item.split("\x1e", 1)) for item in _split(formats) if "\x1e" in item),
    )


def _query(where: str = "", params: tuple = ()) -> list[CalibreBook]:
    library = library_dir()
    if library is None:
        return []
    try:
        with _connect(library) as connection:
            rows = connection.execute(_BOOKS_SQL + where, params).fetchall()
    except sqlite3.Error as error:
        logger.info("could not read the Calibre library: %s", error)
        return []
    return [_row(row) for row in rows]


def all_books() -> list[CalibreBook]:
    """Every book's title and authors; empty when there is no readable Calibre library."""
    return _query(" ORDER BY b.id")


def book(book_id: int) -> CalibreBook | None:
    found = _query(" WHERE b.id = ?", (book_id,))
    return found[0] if found else None


def book_file(record: CalibreBook, fmt: str) -> Path | None:
    library = library_dir()
    name = record.formats.get(fmt)
    if library is None or name is None:
        return None
    path = library / record.path / f"{name}.{fmt.lower()}"
    return path if path.is_file() else None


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


def readable_file(record: CalibreBook, workdir: Path) -> Path:
    """A file lexiflux can import: one of Calibre's own, or one converted to EPUB in `workdir`."""
    for fmt in READABLE_FORMATS:
        if path := book_file(record, fmt):
            return path
    program = converter()
    if program is None:
        raise CalibreReadError("no format lexiflux reads and no Calibre converter")
    for fmt in sorted(record.formats, key=_convert_order):
        source = book_file(record, fmt)
        if source is None or fmt.startswith("ORIGINAL_"):
            continue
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
    raise CalibreReadError("the book has no file")
