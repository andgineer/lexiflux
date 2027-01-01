"""Local OCR derivatives. Only an explicit export may add a format to Calibre."""

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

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
