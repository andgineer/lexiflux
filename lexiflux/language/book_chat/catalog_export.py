"""Explicit, local EPUB additions to the selected Calibre library."""

import filecmp
import hashlib
import logging
import shutil
import sqlite3
import subprocess
import tempfile
import threading
from contextlib import closing
from pathlib import Path

from lexiflux.ebook.book_loader_epub import read_epub
from lexiflux.language.book_chat import calibre, catalog_index, catalog_ocr
from lexiflux.language.book_chat.lexicon import plain

logger = logging.getLogger(__name__)

# Text-bearing ebook inputs only. Never ask Calibre to run a recipe.
INPUTS = {
    "AZW", "AZW3", "AZW4", "CHM", "DJV", "DJVU", "DOCX", "FB2", "FBZ", "HTM", "HTML", "HTMLZ",
    "KEPUB", "LIT", "LRF", "MARKDOWN", "MD", "MOBI", "ODT", "PDB", "PDF", "PML", "PMLZ", "PRC",
    "RTF", "TCR", "TEXT", "TXT", "TXTZ", "XHTML",
}  # fmt: skip
CHANGED = "The library or book changed. Refresh the list and try again."


def _record(folder: Path, key: int) -> calibre.CalibreBook:
    record = calibre.book(key)
    if (
        not calibre.available()
        or not record
        or record.library != folder
        or "EPUB" in record.formats
    ):
        raise calibre.CalibreReadError(CHANGED)
    return record


def _token(record: calibre.CalibreBook, source: Path) -> str:
    info = source.stat()
    identity = (record, source, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return hashlib.sha256(repr(identity).encode()).hexdigest()


def _source(record: calibre.CalibreBook) -> Path:
    source = calibre.source_file(record)
    if source.suffix[1:].upper() not in INPUTS or (
        source.suffix.lower() == ".pdf" and catalog_ocr.cached(record, source).is_file()
    ):
        raise calibre.CalibreReadError(CHANGED)
    return source


def candidates(folder: Path) -> list[dict[str, str | int]]:
    """Read live records only when the reader asks for the conversion list."""
    with closing(calibre.connect_library(folder)) as db:
        records = calibre.records(db, folder)
    result: list[dict[str, str | int]] = []
    for record in records:
        if "EPUB" in record.formats:
            continue
        try:
            source = _source(record)
            result.append(
                {
                    "id": record.id,
                    "title": record.title,
                    "author": record.author,
                    "format": source.suffix[1:].upper(),
                    "token": _token(record, source),
                },
            )
        except (OSError, ValueError, RuntimeError):
            continue
    return result


def _register(record: calibre.CalibreBook, source: Path, token: str, epub: Path) -> str:
    try:
        book = read_epub(str(epub))
        if not any(
            (item := book.get_item_with_id(identifier)) and plain(item.get_content()).strip()
            for identifier, _ in book.spine
        ):
            raise ValueError("No readable text")
    except Exception as exc:  # noqa: BLE001
        raise calibre.CalibreReadError("Invalid EPUB. Check the source and try again.") from exc
    tool = shutil.which("calibredb")
    if not tool and (converter := calibre.converter()):
        tool = str(converter.with_name("calibredb" + converter.suffix))
    if not tool:
        raise calibre.CalibreReadError("Calibre command line tools are unavailable.")
    folder, key = record.library, record.id
    # Conversion may have taken several minutes. Revalidate immediately before writing.
    current = _record(folder, key)
    if _token(current, calibre.source_file(current)) != token:
        raise calibre.CalibreReadError(CHANGED)
    try:
        subprocess.run(  # noqa: S603
            [
                tool,
                "add_format",
                "--dont-replace",
                "--with-library",
                str(folder),
                str(key),
                str(epub),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise calibre.CalibreReadError(
            "Quit Calibre and check library write access, then retry.",
        ) from exc
    updated = calibre.book(key)
    if (
        not updated
        or updated.library != folder
        or updated.library_uuid != record.library_uuid
        or updated.book_uuid != record.book_uuid
        or not (saved := calibre.book_file(updated, "EPUB"))
        or not filecmp.cmp(epub, saved, shallow=False)
        or not source.is_file()
    ):
        raise calibre.CalibreReadError("Could not verify the new EPUB in Calibre.")
    try:
        catalog_index.WORKER.request(folder, "refresh")
    except (sqlite3.Error, OSError, RuntimeError):
        logger.warning("EPUB saved, but could not schedule catalog refresh", exc_info=True)
        return "Index refresh delayed. Use Sync when the index is available."
    return ""


def export_ocr(folder: Path, key: int, token: str) -> str:
    record = _record(folder, key)
    source = calibre.source_file(record)
    epub = catalog_ocr.cached(record, source)
    if source.suffix.lower() != ".pdf" or epub.stem != token or not epub.is_file():
        raise calibre.CalibreReadError(CHANGED)
    return _register(record, source, _token(record, source), epub)


class Converter:
    """One bounded background conversion, independent of indexing and chat."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.folder: Path | None = None
        self.thread: threading.Thread | None = None
        self.job: dict[str, str | int] = {}

    def status(self, folder: Path) -> dict[str, str | int] | None:
        with self.lock:
            return self.job.copy() if self.folder == folder else None

    def start(self, folder: Path, key: int, token: str) -> None:
        record = _record(folder, key)
        source = _source(record)
        if _token(record, source) != token:
            raise calibre.CalibreReadError(CHANGED)
        program = calibre.converter()
        if not program:
            raise calibre.CalibreReadError("Install Calibre to convert books to EPUB.")
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise calibre.CalibreReadError("Another conversion is still running.")
            self.folder = folder
            self.job = {"id": key, "title": record.title, "state": "converting"}
            self.thread = threading.Thread(
                target=self._run,
                args=(record, source, token, program),
                name="calibre-export",
                daemon=True,
            )
            self.thread.start()

    def _run(self, record: calibre.CalibreBook, source: Path, token: str, program: Path) -> None:
        error = warning = ""
        try:
            with tempfile.TemporaryDirectory(prefix="lexiflux-export-") as work:
                epub = Path(work) / "book.epub"
                calibre.run_converter(program, source, epub)
                warning = _register(record, source, token, epub)
        except calibre.CalibreReadError as exc:
            error = str(exc)
        except subprocess.TimeoutExpired:
            error = "Conversion took longer than five minutes."
        except Exception:  # noqa: BLE001
            logger.exception("Could not export Calibre book %s", record.id)
            error = "Conversion failed. Check the source and Calibre installation."
        with self.lock:
            self.job.update(state="failed" if error else "added", error=error, warning=warning)


CONVERTER = Converter()
