"""Local OCR derivatives. Only an explicit export may add a format to Calibre."""

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from lexiflux.ebook.book_loader_epub import read_epub
from lexiflux.language.book_chat import calibre

OCR_SECONDS = 3600


def cached(record: calibre.CalibreBook, source: Path) -> Path:
    info = source.stat()
    return location(record.id, str(source), info.st_size, info.st_mtime_ns, record.languages)


def location(book_id: int, path: str, size: int, modified: int, languages: tuple[str, ...]) -> Path:
    key = (path, book_id, size, modified, languages)
    digest = hashlib.sha256(repr(key).encode()).hexdigest()
    return calibre.FOLDER_FILE.parent / "ocr" / f"{digest}.epub"


def language(record: calibre.CalibreBook) -> str:
    codes = {
        "ger": "deu",
        "fre": "fra",
        "chi": "chi_sim",
        "srp": "srp+srp_latn",
        "hrv": "hrv+srp_latn",
    }
    code = next((lang for lang in record.languages if re.fullmatch("[a-z]{3}", lang)), "eng")
    return codes.get(code, code)


def generate(record: calibre.CalibreBook, source: Path, work: Path) -> Path:
    program = shutil.which("ocrmypdf")
    converter = calibre.converter()
    if not program or not converter:
        raise calibre.CalibreReadError("OCR tools missing")
    text = work / "ocr.txt"
    epub = work / "ocr.epub"
    try:
        subprocess.run(  # noqa: S603
            [
                program,
                "--skip-text",
                "--jobs",
                "2",
                "--output-type",
                "none",
                "--sidecar",
                str(text),
                "-l",
                language(record),
                str(source),
                os.devnull,
            ],
            check=True,
            timeout=OCR_SECONDS,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        content = text.read_text(encoding="utf-8")
        if not content.strip():
            raise calibre.CalibreReadError("OCR produced no text")
        text.write_text(content.replace("\f", "\n\n"), encoding="utf-8")
        subprocess.run(  # noqa: S603
            [
                str(converter),
                str(text),
                str(epub),
                "--input-encoding",
                "utf-8",
                "--paragraph-type",
                "unformatted",
                "--title",
                record.title,
                "--authors",
                record.author or "Unknown",
            ],
            check=True,
            timeout=calibre.CONVERT_SECONDS,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise calibre.CalibreReadError("OCR failed") from exc
    return epub


def publish(epub: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as directory:
        staged = Path(directory) / "book.epub"
        shutil.copyfile(epub, staged)
        staged.replace(target)


def export(folder: Path, key: int, token: str) -> None:
    record = calibre.book(key)
    if not record or record.library != folder or "EPUB" in record.formats:
        raise calibre.CalibreReadError("Record changed. Refresh the list.")
    source = calibre.source_file(record)
    epub = cached(record, source)
    if source.suffix.lower() != ".pdf" or epub.stem != token or not epub.is_file():
        raise calibre.CalibreReadError("Source changed. Sync the library first.")
    try:
        book = read_epub(str(epub))
        if not book.spine or not any(book.get_item_with_id(item) for item, _ in book.spine):
            raise ValueError("Empty spine")
    except Exception as exc:  # noqa: BLE001
        raise calibre.CalibreReadError("Invalid EPUB. Regenerate the searchable copy.") from exc
    converter = calibre.converter()
    tool = shutil.which("calibredb")
    if not tool and converter:
        tool = str(converter.with_name("calibredb" + converter.suffix))
    if not tool:
        raise calibre.CalibreReadError("Calibre command line tools are unavailable.")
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
    if not updated or updated.library != folder or not calibre.book_file(updated, "EPUB"):
        raise calibre.CalibreReadError("Could not verify the new EPUB in Calibre.")
