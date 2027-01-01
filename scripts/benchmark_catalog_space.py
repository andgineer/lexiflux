"""Measure catalog upgrade space on a disposable fixture. See specs/library-space-results.md."""

# Django's app registry must be initialized before importing search code.
# ruff: noqa: E402
import argparse
import json
import os
import resource
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from itertools import batched, groupby
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from unittest.mock import patch

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tests.django_settings")
django.setup()

from lexiflux.language.book_chat import calibre, catalog_migration, catalog_ocr, lexicon
from lexiflux.language.book_chat import catalog_store as store
from lexiflux.language.book_chat import vector_codec as codec

INTERVAL = 0.005
DATABASE = "catalog.sqlite3"


def report(**metrics: object) -> None:
    print(json.dumps(metrics), flush=True)


def files(root: Path) -> Iterator[tuple[str, os.stat_result]]:
    """Count regular files only. In particular, don't follow OCR's source symlinks."""
    for folder, _, names in os.walk(root):
        for name in names:
            path = Path(folder) / name
            with suppress(FileNotFoundError):
                info = path.lstat()
                if stat.S_ISREG(info.st_mode):
                    yield path.relative_to(root).parts[0], info
    # SQLite unlinks the temporary VACUUM database immediately on Unix.
    for fd in os.listdir("/dev/fd"):
        if fd in {"0", "1", "2"}:  # Redirected standard streams may also be unlinked.
            continue
        with suppress(OSError):
            info = os.fstat(int(fd))
            if info.st_nlink == 0 and stat.S_ISREG(info.st_mode):
                yield "unlinked", info


def sample(root: Path) -> tuple[Counter[str], int]:
    sizes: Counter[str] = Counter()
    allocated = 0
    seen = set()
    for category, info in files(root):
        key = info.st_dev, info.st_ino
        if key not in seen:
            seen.add(key)
            sizes[category] += info.st_size
            allocated += info.st_blocks * 512
    return sizes, allocated


@contextmanager
def measure(root: Path, phase: str) -> Iterator[None]:
    stop = Event()
    start = monotonic()
    peak: Counter[str] = Counter()
    maxima: Counter[str] = Counter()
    blocks = readings = 0

    def take() -> None:
        nonlocal peak, maxima, blocks, readings
        sizes, allocated = sample(root)
        readings += 1
        maxima |= sizes
        blocks = max(blocks, allocated)
        if sizes.total() > peak.total():
            peak = sizes

    def poll() -> None:
        while not stop.wait(INTERVAL):
            take()

    take()
    thread = Thread(target=poll)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
    take()
    report(
        phase=phase,
        seconds=round(monotonic() - start, 3),
        samples=readings,
        peak_bytes=peak.total(),
        at_peak=peak,
        max_allocated=blocks,
        independent_maxima=maxima,
        end=sample(root)[0],
    )


def prepare(source: sqlite3.Connection, target: Path) -> None:
    """Recreate only the old storage layout. Expanded vectors cannot measure relevance."""
    bits = store.passage_bits(source)
    if source.execute("SELECT count(distinct segment) FROM documents").fetchone()[0] != 1:
        raise ValueError("Supply a compacted catalog with a single lexical segment")
    with closing(sqlite3.connect(target)) as db:
        db.execute("PRAGMA page_size=4096")
        db.executescript(store.SCHEMA + lexicon.SCHEMA)
        db.execute("PRAGMA user_version=1")
        db.executemany(
            "INSERT INTO books VALUES (?,?,?,?,?,?)",
            source.execute("SELECT * FROM books"),
        )
        db.executemany(
            "INSERT INTO batches VALUES (?,?,?)",
            (
                (book, start, codec.encode(codec.decode(blob, bits), codec.BASELINE))
                for book, start, blob in source.execute("SELECT * FROM batches ORDER BY book,start")
            ),
        )
        db.commit()
        db.execute("PRAGMA journal_mode=WAL")
        report(
            source_bits=bits,
            books=db.execute("SELECT count(*) FROM books").fetchone()[0],
            batches=db.execute("SELECT count(*) FROM batches").fetchone()[0],
            baseline=target.stat().st_size,
        )


def replay(source: sqlite3.Connection, db: sqlite3.Connection) -> None:
    """Split the existing counts by book ID into the worker's 16-document segments."""
    documents = source.execute("SELECT id,signature,length,digest FROM documents ORDER BY id")
    segments = {}
    for index, (key, signature, length, digest) in enumerate(documents):
        segment = index // lexicon.SEGMENT_SIZE + 1
        segments[key] = segment
        db.execute(
            "INSERT INTO documents VALUES (?,?,?,?,?)",
            (key, signature, segment, length, digest),
        )

    def rows() -> Iterator[tuple[str, str, int, int, bytes]]:
        for lookup, form, old, _, blob in source.execute("SELECT * FROM vocabulary"):
            if old != 1:
                raise ValueError("Recompact the source before measuring")
            for segment, group in groupby(lexicon.unpacked(blob), lambda pair: segments[pair[0]]):
                posting = list(group)
                yield lookup, form, segment, len(posting), lexicon.packed(posting)

    for batch in batched(rows(), 50_000):
        with db:
            db.executemany("INSERT INTO vocabulary VALUES (?,?,?,?,?)", batch)


def inputs(folder: Path) -> list[calibre.CalibreBook]:
    """Generate a MOBI and an image-only English PDF outside the measured tree."""
    line = "Readers begin their journey in a hundred different places."
    text = folder / "source.txt"
    text.write_text((line + "\n\n") * 2000, encoding="utf-8")
    converter = calibre.converter()
    gs = shutil.which("gs")
    if not converter or not gs:
        raise RuntimeError("Install ebook-convert and Ghostscript")
    calibre.run_converter(converter, text, folder / "sample.mobi")
    page = "\n".join(f"60 {710 - 30 * i} moveto ({line}) show" for i in range(20))
    script = "%!PS\n/Times-Roman findfont 18 scalefont setfont\n" + (page + "\nshowpage\n") * 4
    subprocess.run(  # noqa: S603
        [
            gs,
            "-q",
            "-dBATCH",
            "-dNOPAUSE",
            "-sDEVICE=pdfimage8",
            "-r200",
            f"-sOutputFile={folder / 'sample.pdf'}",
            "-",
        ],
        input=script.encode(),
        check=True,
    )
    return [
        calibre.CalibreBook(key, "Sample", ("Tester",), ("eng",), ".", {fmt: "sample"}, folder)
        for key, fmt in enumerate(("MOBI", "PDF"), 1)
    ]


def run(source: sqlite3.Connection, root: Path, records: list[calibre.CalibreBook]) -> None:
    path = root / DATABASE
    prepare(source, path)
    with measure(root, "upgrade"), closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        catalog_migration.convert_passages(db)
    for record in records:
        original = calibre.source_file(record)
        with measure(root, original.suffix), tempfile.TemporaryDirectory() as temp:
            text = store.read_text(record, Path(temp))
            if not lexicon.Document.parse(text).counts:
                raise RuntimeError("No text extracted")
            if original.suffix == ".pdf" and not catalog_ocr.cached(record, original).is_file():
                raise RuntimeError("OCR did not produce an EPUB")
        report(input_bytes=original.stat().st_size, characters=len(text))
    with closing(sqlite3.connect(path)) as db:
        with measure(root, "replay"):
            replay(source, db)
        with measure(root, "compact"):
            lexicon.compact(db)
        with measure(root, "maintenance_vacuum"):
            db.execute("VACUUM")
        for sql in (
            "SELECT count(*) FROM batches",
            "SELECT count(*),sum(length) FROM documents",
            "SELECT count(*),sum(frequency) FROM vocabulary",
        ):
            if db.execute(sql).fetchone() != source.execute(sql).fetchone():
                raise RuntimeError("Counts changed during benchmark")
    unit = 1 if sys.platform == "darwin" else 1024
    report(
        final=sample(root)[0],
        rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * unit,
        child_rss_bytes=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * unit,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "catalog",
        type=Path,
        help="Idle, checkpointed catalog with compact word counts",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        # Copy bytes without opening a connection that could create live WAL sidecars.
        snapshot = folder / "input.sqlite3"
        before = args.catalog.stat()
        shutil.copyfile(args.catalog, snapshot)
        after = args.catalog.stat()
        if (
            before.st_mtime_ns != after.st_mtime_ns
            or before.st_ino != after.st_ino
            or any(Path(str(args.catalog) + suffix).exists() for suffix in ("-wal", "-journal"))
        ):
            raise RuntimeError("Supply a closed, checkpointed catalog")
        root = folder / "measured"
        scratch = root / "scratch"
        scratch.mkdir(parents=True)
        env = dict.fromkeys(
            ("TMPDIR", "TMP", "TEMP", "SQLITE_TMPDIR", "CALIBRE_TEMP_DIR"),
            str(scratch),
        )
        env["CALIBRE_CONFIG_DIRECTORY"] = str(scratch / "calibre")
        with (
            patch.dict(os.environ, env),
            patch.object(tempfile, "tempdir", str(scratch)),
            patch.object(calibre, "FOLDER_FILE", root / "library"),
            closing(
                sqlite3.connect(snapshot.as_uri() + "?mode=ro&immutable=1", uri=True),
            ) as source,
        ):
            run(source, root, inputs(folder))


if __name__ == "__main__":
    main()
